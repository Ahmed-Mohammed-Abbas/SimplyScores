class Screen(dict):
    def __init__(self, session):
        dict.__init__(self)
        self.session = session
        # instance attributes Enigma2's own Screen sets: a method of the same name in a
        # plugin screen is hidden by them (e.g. "shown" crashed 1.2 on the receiver)
        self.shown = True
        self.already_shown = False
        self.stand_alone = False
        self.keyboardMode = None
        self.onLayoutFinish = []
        self.onClose = []
        self.onShown = []
        self.closed = False
        self.retval = None
        self.callback = None

    def close(self, *retval):
        assert not self.closed, "screen closed twice"
        self.closed = True
        for fn in self.onClose:
            fn()
        self.retval = retval
        if self.callback:
            self.callback(*retval)

    def setTitle(self, title):
        self.title = title
