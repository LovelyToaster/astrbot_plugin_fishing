"""Bounded reentrant locks shared by fishing, inventory, gacha and social actions."""

import threading
from contextlib import ExitStack, contextmanager
from functools import wraps

ACCOUNT_LOCKS = tuple(threading.RLock() for _ in range(257))


def lock_index(user_id):
    return hash(str(user_id)) % len(ACCOUNT_LOCKS)


@contextmanager
def locked_accounts(*user_ids):
    with ExitStack() as stack:
        for index in sorted({lock_index(uid) for uid in user_ids}):
            stack.enter_context(ACCOUNT_LOCKS[index])
        yield


def account_action(method):
    @wraps(method)
    def wrapped(self, user_id, *args, **kwargs):
        with ACCOUNT_LOCKS[lock_index(user_id)]:
            return method(self, user_id, *args, **kwargs)
    return wrapped


def social_action(method):
    @wraps(method)
    def wrapped(self, thief_id, victim_id, *args, **kwargs):
        with locked_accounts(thief_id, victim_id):
            return method(self, thief_id, victim_id, *args, **kwargs)
    return wrapped
