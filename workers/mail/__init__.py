"""The ``mail`` worker role: sends the account emails (docs/ACCOUNTS.md).

It is the only service with the SMTP credentials and it has no database credentials: the API queues
a validated request (kind, recipient, single-use token) and this worker composes and sends it.
"""
