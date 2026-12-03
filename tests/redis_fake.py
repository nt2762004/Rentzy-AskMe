"""Small Redis test double with TTL and batched pipeline semantics.

Real Redis integration tests remain the authority for server behavior.
"""

from copy import deepcopy
import time


class RedisFake:
    def __init__(self, clock=time.monotonic):
        self.data = {}
        self.deadlines = {}
        self.clock = clock

    def get(self, key):
        if key in self.deadlines and self.clock() >= self.deadlines[key]:
            self.delete(key)
        return deepcopy(self.data.get(key))

    def hgetall(self, key):
        return self.get(key) or {}

    def hget(self, key, field):
        return self.hgetall(key).get(field)

    def set(self, key, value, nx=False, px=None):
        if key in self.deadlines and self.clock() >= self.deadlines[key]:
            self.delete(key)
        if nx and key in self.data:
            return None
        self.data[key] = value
        self.deadlines.pop(key, None)
        if px is not None:
            self.deadlines[key] = self.clock() + px / 1000
        return True

    def hset(self, key, mapping):
        if key in self.deadlines and self.clock() >= self.deadlines[key]:
            self.delete(key)
        self.data.setdefault(key, {}).update(deepcopy(mapping))
        return len(mapping)

    def expire(self, key, seconds):
        if self.get(key) is None:
            return False
        self.deadlines[key] = self.clock() + seconds
        return True

    def setex(self, key, seconds, value):
        self.set(key, value)
        return self.expire(key, seconds)

    def delete(self, *keys):
        count = 0
        for key in keys:
            count += key in self.data
            self.data.pop(key, None)
            self.deadlines.pop(key, None)
        return count

    def pipeline(self, transaction=False):
        assert transaction is False
        return PipelineFake(self)

    def ping(self):
        return True


class PipelineFake:
    def __init__(self, store):
        self.store = store
        self.commands = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.commands.clear()

    def __getattr__(self, name):
        method = getattr(self.store, name)
        def command(*args, **kwargs):
            self.commands.append((method, args, kwargs))
            return self
        return command

    def execute(self):
        commands, self.commands = self.commands, []
        return [method(*args, **kwargs) for method, args, kwargs in commands]
