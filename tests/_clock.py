class Clock:
    """A monotonic clock at a realistic origin, advanced only by `sleep`."""

    def __init__(self):
        self.origin = self.reading = 98765.25
        self.sleeps = []

    def now(self):
        return self.reading

    def elapsed(self):
        return self.reading - self.origin

    def sleep(self, seconds):
        assert seconds > 0
        self.sleeps.append(seconds)
        self.reading += seconds
