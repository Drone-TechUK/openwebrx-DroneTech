"""The list of registered radios: which team each ID belongs to.

    python3 -m owrx.linkmonitor.teams LIST.csv

checks a list and shows how the monitor reads it. The list is a spreadsheet saved
as CSV, one row for each radio, with the columns team, radio and id. Any other
columns are ignored. `example-teams.csv` shows the format.

- ExpressLRS: the last four numbers of the UID, as the radio's web page shows them.
  All six numbers will do too. The firmware release is not needed.
- SiK: the Net ID. If the radios do not hop over the usual 10 channels of the whole band,
  add the columns lowest and highest, in kHz, and channels.
- mLRS: the bind phrase, six characters. Unlike the other IDs it lets anyone join the
  link, so guard it. The monitor never shows it.
- Any other radio, or a radio whose ID is not known yet: leave the ID empty. The
  row is kept as a reminder, and the monitor cannot name that radio.

A list with a mistake in it is refused whole. A wrong name on a link is worse than
none, and two teams with one ID would get exactly that.

The IDs are personal to the teams, so keep the real list out of the repository.
"""

import csv
import io
import re
import sys

from owrx.linkmonitor import elrs, mlrs, sik

COLUMNS = ("team", "radio", "id")
PLAN = ("lowest", "highest", "channels")


class ListError(ValueError):
    """What is wrong with a list: one sentence for each problem."""

    def __init__(self, problems):
        super().__init__("\n".join(problems))
        self.problems = problems


def load(path):
    """The registered radios in a list, for `Monitor(teams=...)`."""
    return read(path)[0]


def read(path):
    """(registered radios, rows without an ID). Raises ListError if anything is wrong.

    A radio is (team, ID): four numbers for ExpressLRS, one for a SiK network, a bind
    phrase for mLRS. A SiK radio with channels of its own is (team, ID, `sik.Plan`).
    A row without an ID is (line, team, radio).
    """
    with open(path, "rb") as f:
        raw = f.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")      # how Excel saves a plain CSV
    return parse(text)


def parse(text):
    lines = csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text))
    header = [cell.strip().lower() for cell in next(lines, [])]
    missing = [name for name in COLUMNS if header.count(name) != 1]
    if missing:
        raise ListError(["The first line must name the columns team, radio and id, once each. Check: " + ", ".join(missing) + "."])
    where = [header.index(name) for name in COLUMNS]
    plan_at = [header.index(name) if name in header else None for name in PLAN]
    entries, waiting, problems, spelling = [], [], [], {}
    for row in lines:
        line = lines.line_num
        team, radio, given = (" ".join(row[i].split()) if i < len(row) else "" for i in where)
        if not (team or radio or given):
            continue
        if not team:
            problems.append("Line %d has no team name." % line)
            continue
        # one team, however the capitals are typed
        team = spelling.setdefault(team.casefold(), team)
        if not given:
            waiting.append((line, team, radio))
            continue
        try:
            uid = _identity(radio, given)
            plan = _plan([row[i].strip() if i is not None and i < len(row) else "" for i in plan_at]) if isinstance(uid, int) else None
            entries.append((line, team, uid, plan))
        except ValueError as e:
            problems.append("Line %d, %s: %s" % (line, team, e))
    problems += _clashes(entries)
    if problems:
        raise ListError(problems)
    # a spare radio may be set to the same ID as the one it replaces
    return list(dict.fromkeys((team, uid, plan) if plan else (team, uid) for _, team, uid, plan in entries)), waiting


def _delimiter(text):
    header = text.split("\n", 1)[0]
    return max(",;\t", key=header.count)


def _identity(radio, given):
    words = re.findall(r"[a-z0-9]+", radio.lower())
    kinds = [kind for kind, names in (("elrs", ("expresslrs", "elrs")), ("sik", ("sik",)), ("mlrs", ("mlrs",))) if set(names) & set(words)]
    if len(kinds) != 1:
        raise ValueError('radio "%s" must be ExpressLRS, SiK or mLRS to have an ID. For any other radio, leave the ID empty.' % radio)
    if kinds[0] == "mlrs":
        return _phrase(given)
    if re.search(r"[^\d\s.,:;/-]", given):
        raise ValueError('ID "%s" must be made of ordinary numbers only.' % given)
    numbers = [int(n) for n in re.findall(r"\d+", given)]
    return _uid(given, numbers) if kinds[0] == "elrs" else _network(given, numbers)


def _phrase(given):
    phrase = given.lower()
    if not mlrs.is_phrase(phrase):
        raise ValueError("an mLRS bind phrase has six characters: letters, digits, or any of _ # - and the full stop.")
    return phrase


def _plan(given):
    """The channels a SiK radio hops over, if they are not the usual ones."""
    if not any(given):
        return None
    try:
        low, high, count = (int(float(x)) for x in given)
    except ValueError:
        raise ValueError("fill in all of lowest, highest and channels with numbers, or none of them.")
    if not 2 <= count <= 50 or not low < high or not any(a <= low and high <= b for a, b in ((414000, 460000), (849000, 935000))):
        raise ValueError("lowest and highest must be in kHz, such as 865000 and 868000, and channels from 2 to 50.")
    plan = sik.Plan(low * 1000, high * 1000, count)
    return None if plan in sik.PLANS else plan


def _uid(given, numbers):
    if len(numbers) not in (4, 6):
        raise ValueError('ExpressLRS ID "%s" must be the last four numbers of the UID, such as 163, 31, 76, 136.' % given)
    if max(numbers) > 255:
        raise ValueError('ExpressLRS ID "%s" has a number above 255.' % given)
    if not any(numbers[-4:]):
        raise ValueError("an ExpressLRS ID of all zeros means that the radio has not been bound yet.")
    # the first two of six never reach the air
    return tuple(numbers[-4:])


def _network(given, numbers):
    if not re.fullmatch(r"\d+(\.0+)?", given):
        raise ValueError('Net ID "%s" must be a single number.' % given)
    if numbers[0] == sik.FACTORY_ID:
        raise ValueError("Net ID %d is the factory setting, which any SiK radio may be using. Give this team a Net ID of its own."
                         % sik.FACTORY_ID)
    if numbers[0] >= sik.USUAL_IDS:
        raise ValueError("Net ID %d is too high. The monitor can only work out 0 to %d." % (numbers[0], sik.USUAL_IDS - 1))
    return numbers[0]


def describe(uid, plan=None):
    if isinstance(uid, str):
        return "mLRS bind phrase (hidden)"
    if isinstance(uid, int):
        return "Net ID %d" % uid + (", %d to %d kHz in %d channels" % (plan.low // 1000, plan.high // 1000, plan.channels) if plan else "")
    return "ExpressLRS ID " + ", ".join(map(str, uid))


def _alike(a, b):
    return mlrs.alike(a, b) if isinstance(a, str) else not isinstance(a, int) and elrs.alike(a, b)


def _clashes(entries):
    problems = []
    for i, (line, team, uid, _) in enumerate(entries):
        for other_line, other, theirs, _ in entries[:i]:
            if other == team or type(uid) is not type(theirs):
                continue
            pair = "Lines %d and %d: %s and %s" % (other_line, line, other, team)
            if uid == theirs:
                problems.append("%s have the same %s. One of them must change it." % (pair, describe(uid).replace(" (hidden)", "")))
            elif _alike(uid, theirs):
                problems.append("%s have IDs that make their radios hop alike, so they cannot be told apart. One of them must change it." % pair)
    return problems


def _count(n, thing):
    return "%d %s%s" % (n, thing, "" if n == 1 else "s")


def main(path):
    try:
        entries, waiting = read(path)
    except OSError as e:
        print("Cannot read %s: %s" % (path, e.strerror or e))
        return 1
    except ListError as e:
        print("%s cannot be used until this is fixed:" % path)
        for problem in e.problems:
            print("  " + problem)
        return 1
    teams = {}
    for team, *radio in entries:
        teams.setdefault(team, []).append(describe(*radio))
    print("%s is ready to use: %s, %s." % (path, _count(len(entries), "radio"), _count(len(teams), "team")))
    for team, ids in teams.items():
        print("  %s: %s" % (team, "; ".join(ids)))
    if waiting:
        print("These rows have no ID, so the monitor cannot name them:")
        for line, team, radio in waiting:
            print("  Line %d, %s: %s" % (line, team, radio or "no radio given"))
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python3 -m owrx.linkmonitor.teams LIST.csv")
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
