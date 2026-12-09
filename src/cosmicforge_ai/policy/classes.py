"""Data classes (PDR section 9.1). Every record the platform handles carries exactly one."""

from enum import StrEnum


class DataClass(StrEnum):
    PUBLIC = "public"
    PUBLIC_PRODUCT = "public_product"
    INTERNAL = "internal"
    AGGREGATE = "aggregate"
    PERSONAL_OPERATIONAL = "personal_operational"
    FINANCIAL = "financial"
    COMMUNICATIONS = "communications"
    TENANT_CONFIDENTIAL = "tenant_confidential"
    HEALTH = "health"
    E2EE = "e2ee"
    SECRET = "secret"  # noqa: S105 - the class name, not a secret
