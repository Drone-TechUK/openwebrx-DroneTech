"""The ExpressLRS hop sequence and working the link ID out from it.

Only four of the six bind-ID bytes ever reach the air: OtaGetUidSeed (OTA.cpp)
uses UID[2..5], and the receiver's bind handler sets UID[0]=UID[1]=0 (rx_main.cpp,
OnELRSBindMSP). So these tests treat the four-byte UID as the whole on-air identity.
"""

import time
from unittest import TestCase

from owrx.linkmonitor import elrs


class ElrsTest(TestCase):
    def test_block_is_a_permutation_with_the_sync_channel_first(self):
        block = elrs.fhss_block(elrs.uid_seed((0xA3, 0x1F, 0x4C, 0x88)), 13)
        self.assertEqual(sorted(block), list(range(13)))
        self.assertEqual(block[0], 6)      # sync channel = freq_count // 2

    def test_seed_and_uid_round_trip(self):
        uid = (0x12, 0x34, 0x56, 0x78)
        self.assertEqual(elrs.seed_uid(elrs.uid_seed(uid)), uid)

    def test_one_bit_changes_the_whole_order(self):
        seed = elrs.uid_seed((0xA3, 0x1F, 0x4C, 0x88))
        self.assertNotEqual(elrs.fhss_block(seed, 13), elrs.fhss_block(seed ^ 1, 13))

    def test_a_registered_id_is_matched_and_others_are_not(self):
        uid = (0xA3, 0x1F, 0x4C, 0x88)
        block = elrs.fhss_block(elrs.uid_seed(uid), 13)
        found = elrs.match_uid(block, 13, [(1, 2, 3, 4), uid, (0xFF, 0, 0x12, 0x34)])
        self.assertEqual(found, [uid])

    def test_the_seed_is_recovered_by_search(self):
        # a short window that holds the seed, to keep the test quick; the full
        # 32-bit search is the same code with no limit
        seed = elrs.uid_seed((0x00, 0x00, 0x4C, 0x88))
        block = elrs.fhss_block(seed, 13)
        found = elrs.recover_seed(block, 13, limit=1 << 22)
        self.assertIn(seed, found)

    def test_a_24ghz_block_is_the_right_size(self):
        block = elrs.fhss_block(elrs.uid_seed((1, 2, 3, 4)), elrs.DOMAINS["ISM2G4"])
        self.assertEqual(sorted(block), list(range(80)))
        self.assertEqual(block[0], 40)
