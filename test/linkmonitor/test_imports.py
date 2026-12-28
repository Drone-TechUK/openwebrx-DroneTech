from unittest import TestCase


class ImportTest(TestCase):
    def test_the_decoder_monitors_are_still_importable(self):
        # the DRM and TETRA decoders need these: a package named owrx.monitor would hide them
        from owrx.monitor import FileMonitor, SocketMonitor
        self.assertTrue(issubclass(SocketMonitor, object) and issubclass(FileMonitor, object))
