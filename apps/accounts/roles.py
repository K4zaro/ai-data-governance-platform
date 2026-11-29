from enum import StrEnum


class Role(StrEnum):
    AI_ENGINEER = "AI_ENGINEER"
    DATA_OWNER = "DATA_OWNER"
    DATA_STEWARD = "DATA_STEWARD"
    COMPLIANCE_OFFICER = "COMPLIANCE_OFFICER"
    DPO = "DPO"
    ADMIN = "ADMIN"


ROLE_NAMES = tuple(role.value for role in Role)
