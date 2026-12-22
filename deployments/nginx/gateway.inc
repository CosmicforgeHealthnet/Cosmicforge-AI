# CosmicForge AI on the VPS's shared nginx gateway (container cosmic_gateway_dev):
#   ai.cosmicforgetech.com      production (main)    -> cosmicforge-ai-nginx
#   dev-ai.cosmicforgetech.com  staging (staging)    -> cosmicforge-ai-staging-nginx
# Installed as /etc/letsencrypt/cosmicforge-ai-gateway/api.inc and included once in the
# gateway's http block. Upstreams are variables resolved per request, so the gateway
# still starts, and every other application keeps working, when a stack is stopped.
# Certificates: certbot webroot /etc/letsencrypt/cosmicforge-ai-gateway/web.

server {
    listen 80;
    server_name ai.cosmicforgetech.com dev-ai.cosmicforgetech.com;
    location ^~ /.well-known/acme-challenge/ { root /etc/letsencrypt/cosmicforge-ai-gateway/web; }
    location / { return 308 https://$host$request_uri; }
}

server {
    listen 443 ssl;
    http2 on;
    server_name ai.cosmicforgetech.com;
    ssl_certificate /etc/letsencrypt/live/ai.cosmicforgetech.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/ai.cosmicforgetech.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 2m;
    add_header Strict-Transport-Security "max-age=31536000" always;
    resolver 127.0.0.11 valid=10s;

    location / {
        set $cosmicforge_ai http://cosmicforge-ai-nginx:80;
        proxy_pass $cosmicforge_ai;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        # The real client only; anything the client sent is replaced.
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        # Server-Sent Events: pass events through at once, keep the stream open.
        proxy_buffering off;
        proxy_read_timeout 1h;
    }
}

server {
    listen 443 ssl;
    http2 on;
    server_name dev-ai.cosmicforgetech.com;
    ssl_certificate /etc/letsencrypt/live/dev-ai.cosmicforgetech.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/dev-ai.cosmicforgetech.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 2m;
    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header X-Robots-Tag "noindex" always;
    resolver 127.0.0.11 valid=10s;

    location / {
        set $cosmicforge_ai_staging http://cosmicforge-ai-staging-nginx:80;
        proxy_pass $cosmicforge_ai_staging;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_buffering off;
        proxy_read_timeout 1h;
    }
}
