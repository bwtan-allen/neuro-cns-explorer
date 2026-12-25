"""Open the committed snapshot in the real app. The refresh workflow runs this before it publishes new data."""
import unittest

from test_app import APP, AppTest


class PublishedSnapshotTests(unittest.TestCase):
    def test_every_view_opens_the_published_data(self):
        app = AppTest.from_file(str(APP), default_timeout=120).run()
        for view in app.radio(key="view").options:
            with self.subTest(view=view):
                app.radio(key="view").set_value(view).run()
                self.assertEqual([error.value for error in [*app.exception, *app.error]], [])


if __name__ == "__main__":
    unittest.main()
