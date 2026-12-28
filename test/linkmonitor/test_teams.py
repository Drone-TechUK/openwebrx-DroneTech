"""The list of registered radios, and the mistakes it must refuse."""

import contextlib
import io
import os
import tempfile
from unittest import TestCase

from owrx.linkmonitor import teams

AQUILA = 'Aquila,ExpressLRS,"163, 31, 76, 136"\n'


def parse(rows, header="team,radio,id\n"):
    return teams.parse(header + rows)


class TeamListTest(TestCase):
    def refused(self, rows, *words, **options):
        with self.assertRaises(teams.ListError) as caught:
            parse(rows, **options)
        for word in words:
            self.assertIn(word, str(caught.exception))
        return caught.exception.problems

    def test_the_example_list_is_the_one_the_simulation_uses(self):
        from owrx.linkmonitor.scenarios import AQUILA, HARRIER, TEAMS

        self.assertEqual(len(TEAMS), 10)
        self.assertIn(("Team 5 Osprey", "osprey"), TEAMS)
        self.assertIn(("Team 3 Aquila", AQUILA), TEAMS)
        self.assertIn(("Team 9 Harrier", HARRIER), TEAMS)
        self.assertIn(("Team 3 Aquila", 103), TEAMS)

    def test_ids_are_read_however_they_are_punctuated(self):
        for given in ('"163, 31, 76, 136"', "163 31 76 136", "163.31.76.136", '"163,31,76,136"', '"12, 200, 163, 31, 76, 136"'):
            with self.subTest(given=given):
                self.assertEqual(parse("Aquila,ELRS,%s\n" % given)[0], [("Aquila", (163, 31, 76, 136))])
        self.assertEqual(parse("Aquila,Holybro SiK,103\nKestrel,sik,107.0\n")[0], [("Aquila", 103), ("Kestrel", 107)])

    def test_other_columns_blank_rows_and_order_do_not_matter(self):
        entries, waiting = parse("ann@example.com,103,,SiK, Team  3 \n,,,,\n", "Contact,ID,Notes,Radio,Team\n")
        self.assertEqual((entries, waiting), ([("Team 3", 103)], []))

    def test_a_radio_without_an_id_is_kept_as_a_reminder(self):
        entries, waiting = parse(AQUILA + "Kestrel,FrSky,\nFalcon,ExpressLRS,\n")
        self.assertEqual(len(entries), 1)
        self.assertEqual(waiting, [(3, "Kestrel", "FrSky"), (4, "Falcon", "ExpressLRS")])

    def test_two_teams_cannot_share_an_id(self):
        problem, = self.refused(AQUILA + 'Kestrel,ExpressLRS,"163, 31, 76, 136"\n', "same ExpressLRS ID")
        self.assertTrue(problem.startswith("Lines 2 and 3: Aquila and Kestrel"))
        self.refused("Aquila,SiK 433,103\nKestrel,SiK 868,103\n", "same Net ID 103")
        # nor may their radios hop alike
        self.refused(AQUILA + 'Kestrel,ExpressLRS,"35, 31, 76, 136"\n', "cannot be told apart")
        self.refused(AQUILA + 'Kestrel,ExpressLRS,"163, 31, 76, 143"\n', "cannot be told apart")

    def test_a_teams_own_spare_may_share_its_id(self):
        entries, _ = parse(AQUILA + AQUILA.replace("Aquila", "AQUILA"))
        self.assertEqual(entries, [("Aquila", (163, 31, 76, 136))])

    def test_ids_that_would_mislead_are_refused(self):
        self.refused("Aquila,SiK,25\n", "Line 2, Aquila", "factory setting")
        self.refused("Aquila,SiK,500\n", "too high")
        self.refused('Aquila,SiK,"163, 31, 76, 136"\n', "single number")
        self.refused("Aquila,ExpressLRS,103\n", "last four numbers")
        self.refused('Aquila,ExpressLRS,"163, 31, 76, 256"\n', "above 255")
        self.refused('Aquila,ExpressLRS,"0, 0, 0, 0"\n', "not been bound")
        self.refused("Aquila,ExpressLRS,a3:1f:4c:88\n", "ordinary numbers")
        self.refused("Aquila,ExpressLRS,my secret phrase\n", "ordinary numbers")
        self.refused("Aquila,FrSky,103\n", "must be ExpressLRS, SiK or mLRS")
        self.refused(",SiK,103\n", "Line 2 has no team name")

    def test_an_mlrs_radio_is_known_by_its_bind_phrase(self):
        self.assertEqual(parse("Osprey,Matek mLRS,Team.5\n")[0], [("Osprey", "team.5")])
        self.refused("Osprey,mLRS,teamfive\n", "six characters")
        problem, = self.refused("Osprey,mLRS,team.5\nKite,mLRS,TEAM.5\n", "same mLRS bind phrase")
        self.assertNotIn("team.5", problem.lower())     # the phrase opens the link, so it is never repeated

    def test_a_sik_radio_may_have_channels_of_its_own(self):
        header = "team,radio,id,lowest,highest,channels\n"
        entries, _ = parse("Osprey,SiK,103,865000,868000,20\nKite,SiK,104,,,\nLark,SiK,105,433050,434790,10\n", header)
        self.assertEqual(entries, [("Osprey", 103, (865000000, 868000000, 20)), ("Kite", 104), ("Lark", 105)])
        self.refused("Osprey,SiK,103,865000,,20\n", "all of lowest, highest and channels", header=header)
        self.refused("Osprey,SiK,103,865,868,20\n", "in kHz", header=header)

    def test_every_problem_is_reported_at_once(self):
        problems = self.refused("Aquila,SiK,25\nKestrel,SiK,900\nFalcon,SiK,104\nHarrier,SiK,104\n")
        self.assertEqual(len(problems), 3)

    def test_the_columns_must_be_named(self):
        self.refused(AQUILA, "first line", header="")
        self.refused("", "radio", header="team,id\n")
        self.refused("", "first line", header="")

    def write(self, data):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "teams.csv")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_files_saved_by_excel_are_read(self):
        for data in ("\ufeffteam,radio,id\r\nCaf\u00e9,SiK,103\r\n".encode("utf-8"), "team;radio;id\r\nCaf\u00e9;SiK;103\r\n".encode("cp1252")):
            self.assertEqual(teams.load(self.write(data)), [("Caf\u00e9", 103)])

    def test_the_command_says_whether_a_list_can_be_used(self):
        def check(path):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                return teams.main(path), out.getvalue()

        code, said = check(self.write(("team,radio,id\n" + AQUILA + "Kestrel,FrSky,\n").encode()))
        self.assertEqual(code, 0)
        self.assertIn("1 radio, 1 team.", said)
        self.assertIn("Line 3, Kestrel: FrSky", said)
        code, said = check(self.write(b"team,radio,id\nAquila,SiK,25\n"))
        self.assertEqual(code, 1)
        self.assertIn("cannot be used", said)
        self.assertEqual(check("/no/such/list.csv")[0], 1)
