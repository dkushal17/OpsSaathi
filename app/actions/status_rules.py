"""Which status a claim can move to. No AI is used, and nothing is saved here.

Used by: app/actions/propose.py and app/actions/find_claim.py.
Edit here: to allow or block a status change. Change STS-01, section 2 too: a test compares the two.
"""

# From -> to. A status with an empty list is final.
ALLOWED_CHANGES = {
    "Registered": ["Documents Pending", "Under Review"],
    "Documents Pending": ["Under Review", "Closed"],
    "Under Review": ["Documents Pending", "Approved", "Rejected"],
    "Approved": ["Settled"],
    "Settled": [],
    "Rejected": [],
    "Closed": [],
}

# STS-01, section 1 says that under review "all documents are received". So a missing one blocks these.
NEED_ALL_DOCUMENTS = ["Under Review", "Approved"]


def is_allowed(old_status: str, new_status: str) -> bool:
    return new_status in ALLOWED_CHANGES[old_status]


def is_final(status: str) -> bool:
    return not ALLOWED_CHANGES[status]
