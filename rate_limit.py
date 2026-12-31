from collections import defaultdict, deque
from math import ceil
from threading import Lock
from time import monotonic


class ChatRateLimiter:
    """Single-process sliding-window limit per authenticated account."""

    def __init__(self, limit=10, window=60):
        self.limit = limit
        self.window = window
        self.requests = defaultdict(deque)
        self.lock = Lock()

    def retry_after(self, user_id: int) -> int:
        """Record an allowed request, or return seconds until the next one."""
        with self.lock:
            now = monotonic()
            history = self.requests[user_id]
            while history and now - history[0] >= self.window:
                history.popleft()
            if len(history) >= self.limit:
                return max(1, ceil(self.window - (now - history[0])))
            history.append(now)
            return 0
