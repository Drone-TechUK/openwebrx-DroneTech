"""The ExpressLRS hop sequence and working the link ID out from it.

Only four of the six bind-ID bytes ever reach the air: OtaGetUidSeed (OTA.cpp)
uses UID[2..5], and the receiver's bind handler sets UID[0]=UID[1]=0 (rx_main.cpp,
OnELRSBindMSP). So these tests treat the four-byte UID as the whole on-air identity.
"""

import time
from unittest import TestCase

from owrx.linkmonitor import elrs


# The first channels that ExpressLRS itself gives the ID 163, 31, 76, 136, from its own
# FHSSrandomiseFHSSsequence() compiled from releases 2.5.2, 3.6.4 and 4.1.0.
UID = (163, 31, 76, 136)
FIRMWARE = {
    (2, 80): [40, 64, 21, 50, 17, 43, 55, 25, 65, 19, 3, 59, 7, 76, 46, 23],
    (2, 13): [6, 10, 1, 4, 11, 9, 3, 5, 8, 2, 12, 0, 7, 6, 0, 8],
    (3, 80): [41, 42, 32, 36, 63, 3, 17, 33, 31, 53, 46, 52, 51, 66, 26, 37],
    (3, 13): [7, 3, 1, 0, 11, 9, 6, 10, 2, 8, 4, 12, 5, 7, 6, 4],
    (4, 80): [40, 5, 9, 8, 60, 15, 46, 66, 2, 38, 53, 16, 17, 32, 25, 76],
    (4, 13): [6, 4, 3, 5, 0, 10, 11, 8, 1, 9, 7, 12, 2, 6, 9, 2],
}


class ElrsTest(TestCase):
    def test_the_hop_order_is_the_firmwares_own(self):
        for (release, count), channels in FIRMWARE.items():
            with self.subTest(release=release, count=count):
                self.assertEqual(elrs.hop_order(UID, count, release)[:16].tolist(), channels)
                self.assertEqual(elrs.fhss_block(elrs.uid_seed(UID, release), count, release)[:13], channels[:13])

    def test_an_id_is_matched_in_every_release(self):
        others = [(1, 2, 3, 4), (92, 178, 25, 64)]
        for release in elrs.RELEASES:
            order = elrs.hop_order(UID, 13, release).tolist()
            heard = [(hop, order[(hop + 50) % len(order)]) for hop in range(40)]
            uid, _, phase, found = elrs.match_offset(heard, 13, others + [UID])
            self.assertEqual((uid, phase, found), (UID, 50, release))
            self.assertIsNone(elrs.match_offset(heard, 13, others))

    def test_ids_that_give_one_hop_order_are_alike(self):
        # the seed's top bit does nothing, and 3.x and 4.x differ by 3 ^ 4
        self.assertTrue(elrs.alike(UID, (163 - 128, 31, 76, 136)))
        self.assertEqual(elrs.hop_order(UID, 80, 4).tolist(), elrs.hop_order((163 - 128, 31, 76, 136), 80, 4).tolist())
        self.assertTrue(elrs.alike(UID, (163, 31, 76, 136 ^ 3 ^ 4)))
        self.assertFalse(elrs.alike(UID, (163, 31, 76, 137)))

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
