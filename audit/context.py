from contextvars import ContextVar

_current_audit_context = ContextVar('current_audit_context', default=None)


def set_audit_context(user=None, ip_address=None, path=''):
    """Store the current HTTP request's actor, IP, and path for signal-based audit logging."""
    return _current_audit_context.set({
        'user': user,
        'ip_address': ip_address,
        'path': (path or '')[:255],
    })


def reset_audit_context(token):
    """Restore previous audit context when the request ends."""
    if token is not None:
        _current_audit_context.reset(token)


def get_audit_context():
    """Return dict with keys (user, ip_address, path) or None if outside a request."""
    return _current_audit_context.get()
