# Security

## Reporting a vulnerability

Do not open a public issue. Report suspected vulnerabilities privately to the CosmicForge engineering security contact, with steps to reproduce and the affected component. We acknowledge reports within two working days.

## Security principles

- Zero trust: every request is authenticated; every product call is scoped to one user and one operation.
- Authorization is checked when tools are offered, when steps are validated, and by the product API itself.
- Confirmations are cryptographically bound to the exact action. Changing an amount invalidates the confirmation.
- Idempotency keys and reconciliation prevent duplicate writes.
- Untrusted content (web pages, documents, product data) is isolated from instructions to the model.
- Health data, credentials and encrypted content are never stored in AI memory or used for training.
- Kill switches for models, providers, agents, tools, products, writes, trading and the whole platform take effect within 60 seconds.
- Secrets live in Infisical, never in code, images or logs.
- Dependencies are locked and scanned; images are scanned and signed before production.

See section 17 of the development specification for the full threat model.
