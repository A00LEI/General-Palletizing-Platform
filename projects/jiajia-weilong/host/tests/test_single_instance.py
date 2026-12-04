from __future__ import annotations

import os
import unittest
import uuid

from pallet_host.single_instance import SingleInstanceGuard


@unittest.skipUnless(os.name == "nt", "Windows named mutex behavior is only available on Windows")
class SingleInstanceTests(unittest.TestCase):
    def test_second_guard_is_rejected_until_first_guard_releases(self) -> None:
        name = "Local\\JiajiaWeilong.PalletHost.Test.{}".format(uuid.uuid4().hex)
        first = SingleInstanceGuard(name, "single-instance-test")
        second = SingleInstanceGuard(name, "single-instance-test")
        third = SingleInstanceGuard(name, "single-instance-test")
        try:
            self.assertTrue(first.acquire())
            self.assertFalse(second.acquire())
            first.release()
            self.assertTrue(third.acquire())
        finally:
            first.release()
            second.release()
            third.release()

if __name__ == "__main__":
    unittest.main()
