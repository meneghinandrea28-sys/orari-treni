"""Download the official timetables, rebuild the file used by the app and check it before replacing the old one.

Usage: python tools/update_timetable.py C:/dev/app_treni/raw [--offline]
Made to run by itself every day: a source is downloaded again only when it changed, one request at a time for each host.
If a source does not answer or sends a broken file, the copy of the last time is used. If the result looks wrong nothing is
replaced and the exit code is 1.
"""
import collections, concurrent.futures as cf, datetime as dt, gzip, hashlib, json, math, os, pathlib, re, shutil, subprocess, sys, time, urllib.parse, zipfile

RAW = pathlib.Path(sys.argv[1])
HERE = pathlib.Path(__file__).resolve().parent
# In the public repository that updates the timetable all the files are in one folder.
ASSETS = (HERE if (HERE / "stations.tsv").exists() else HERE.parent / "app/src/main/assets") 
STATE = RAW / "sources.json"
UA = "TreniApp/0.5"
NAP = "https://www.cciss.it/nap/mmtis/public"
TODAY = dt.date.today()


def timetable_year(day):
    """European timetables change on the Sunday after the second Saturday of December, and are named after the year they end."""
    first = dt.date(day.year, 12, 1)
    change = first + dt.timedelta((5 - first.weekday()) % 7 + 8)
    return day.year + (day >= change)


def curl(*args):
    """curl and not urllib: Python can trip over an old root in the Windows store. curl still verifies the certificate."""
    return subprocess.run(["curl", "-fsSL", "--retry", "1", "--connect-timeout", "20", "-A", UA, *args], capture_output=True, check=True).stdout


def page(url):
    return curl("-m", "60", url).decode("utf-8", "replace")


def nap(dataset, profile):
    """The last file accepted by the Italian access point. Its address changes at every publication."""
    def find():
        text = page(f"{NAP}/en/catalog/Dataset/{dataset}")
        start = text.index(f"{profile} - Profilo NeTEx")
        return NAP + re.search(r"/api/v1/download/blob/Asset/\d+/checkedResource", text[start:])[0]
    return find


def austria():
    text = page("https://data.oebb.at/de/datensaetze~soll-fahrplan-gtfs~")
    return re.search(rf"https://[^\"']*GTFS_Fahrplan_{timetable_year(TODAY)}\.zip", text)[0]


def lombardy():
    """Its address changes with the file."""
    blob = json.loads(page("https://www.dati.lombardia.it/api/views/3z4k-mxz9.json"))["blobId"]
    return f"https://www.dati.lombardia.it/api/views/3z4k-mxz9/files/{blob}"


def switzerland():
    year = timetable_year(TODAY)
    found = json.loads(page(f"https://opendata.swiss/api/3/action/package_show?id=timetable-{year}-gtfs2020"))["result"]["resources"]
    links = [x for r in found for x in (r.get("download_url"), r.get("url")) if x and re.search(rf"gtfs_fp{year}_\d+\.zip", x)]
    return max(links, key=lambda x: re.search(r"_(\d+)\.zip", x)[1])


# file, where it is, days between two downloads of the big ones
SOURCES = [
    ("netex/ITALO.gz", nap(1813935, "IT-IT-ITALO"), 1),
    ("netex/EAV.gz", nap(1481, "IT-ITF3-EAV_GOM_FER"), 1),
    ("netex/FNB.gz", nap(1860, "IT-ITF4-FNB"), 1),
    ("netex/FDG.gz", nap(1860, "IT-ITF4-FDG"), 1),
    ("netex/FAL.gz", nap(1860, "IT-ITF4-FAL"), 1),
    ("netex/ARST.gz", nap(396554, "IT-ITG2-ARST"), 1),
    ("netex/TUA.gz", nap(1341, "IT-ITF1-TUA-MAAS"), 1),
    ("netex/AMT.gz", nap(1604, "IT-ITC3-AMT"), 1),
    ("netex/TRENITALIA.gz", nap(1077621, "IT-IT-TRENITALIA"), 1),
    ("gtfs/TRENORD.zip", lombardy, 1),
    ("gtfs/TRENTINO_X.zip", lambda: "https://www.trentinotrasporti.it/opendata/google_transit_extraurbano_tte.zip", 1),
    ("ops/eav_home.html", lambda: "https://orariotreni.eavsrl.it/", 7),
    ("gtfs/OBB.zip", austria, 6),
    ("gtfs/SBB.zip", switzerland, 6),
    ("gtfs/SNCF.zip", lambda: "https://eu.ftp.opendatasoft.com/sncf/plandata/Export_OpenData_SNCF_GTFS_NewTripId.zip", 1),
    ("gtfs/TIF.zip", lambda: "https://www.data.gouv.fr/api/1/datasets/r/bdecea2c-ebc9-4f22-812d-927e4a2e4bad", 1),
    ("gtfs/SI.zip", lambda: "https://gitlab.com/api/v4/projects/derp-si%2Fgtfs-generators/packages/generic/IJPP/latest/ijpp_intl_gtfs.zip", 6),
]


def sound(path, name):
    """Complete and readable: a page with an error message is not a timetable."""
    if name.endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            return "stop_times.txt" in z.namelist() and z.testzip() is None
    if name.endswith(".gz"):
        with gzip.open(path) as f:
            head = f.read(4096)
            while f.read(1 << 22):
                pass
        return b"PublicationDelivery" in head
    return b'"visualizzato"' in path.read_bytes()


def refresh(name, where, every, known):
    path = RAW / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and known.get("checked") and (TODAY - dt.date.fromisoformat(known["checked"])).days < every:
        return "checked recently", known
    url = where()
    # The national files have no date, but their address changes. Elsewhere the server says if the file changed.
    fixed = "/Asset/" in url or "/files/" in url
    if path.exists() and fixed and known.get("url") == url:
        return "unchanged", {**known, "checked": str(TODAY)}
    # Asked before the download: the Austrian server sends its 170 MB even when told that we have them.
    modified = "" if fixed else curl("-m", "60", "-I", "-o", os.devnull, "-w", "%header{last-modified}", url).decode().strip()
    if path.exists() and modified and known.get("url") == url and known.get("modified") == modified:
        return "unchanged", {**known, "checked": str(TODAY)}
    part = path.with_name(path.name + ".part")
    curl("-m", "900", "-o", str(part), url)
    if not sound(part, name):
        part.unlink()
        raise ValueError("not a valid file")
    os.replace(part, path)
    return f"new, {path.stat().st_size / 1e6:.1f} MB", {"url": url, "modified": modified, "checked": str(TODAY)}


def download():
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    groups = collections.defaultdict(list)
    for source in SOURCES:
        groups["nap" if source[0].startswith("netex/") else source[0]].append(source)

    def run(group):
        out, silent = [], False
        for name, where, every in group:
            started = time.time()
            try:
                if silent:
                    raise ConnectionError("the same site has just not answered")
                result, state[name] = refresh(name, where, every, state.get(name, {}))
            except Exception as e:
                # curl: 7 is no connection, 28 is too much time.
                silent = silent or getattr(e, "returncode", 0) in (7, 28)
                result = f"FAILED, the old copy stays: {type(e).__name__} {(getattr(e, 'stderr', b'') or b'').decode(errors='replace').strip() or e}"[:250]
            out.append(f"{name:22} {time.time() - started:5.0f}s  {result}")
        return out

    with cf.ThreadPoolExecutor(5) as pool:
        for done in cf.as_completed([pool.submit(run, g) for g in groups.values()]):
            lines = done.result()
            print("\n".join(lines), flush=True)
            if "GITHUB_ACTIONS" in os.environ:
                print(*(f"::warning::{line}" for line in lines if "FAILED" in line), sep="\n", flush=True)
    STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")
    # Changes only with the files: the public repository uses it to know when to keep a new copy of this folder.
    files = sorted((name, s.get("url"), s.get("modified")) for name, s in state.items())
    (RAW / "version.txt").write_text(hashlib.sha256(json.dumps(files).encode()).hexdigest()[:16], encoding="utf-8")


def sections(path):
    """Each source with its first day, the days covered, its operators, stations, services and trains."""
    out = []
    for line in open(path, encoding="utf-8"):
        r = line.rstrip("\n").split("\t")
        if r[0] == "D":
            out.append((dt.date.fromisoformat(r[1]), int(r[2]), {"V": [], "S": [], "C": [], "T": []}))
        else:
            out[-1][2][r[0]].append(r)
    return out


def summary(path):
    """For each operator: name, last day and number of trains in the next seven days."""
    found = {}
    for first, days, rows in sections(path):
        services = [int(r[1], 16) for r in rows["C"]]
        trains = collections.Counter()
        for r in rows["T"]:
            for d in range(7):
                i = (TODAY - first).days + d
                if 0 <= i < days and services[int(r[3])] >> (days - 1 - i) & 1:
                    trains[int(r[1])] += 1
        found.update({v[1]: (v[2], v[3], trains[i]) for i, v in enumerate(rows["V"])})
    return found


def content(path, start, days):
    """What the file says about some days, whatever the order and the day it was made."""
    found = set()
    for first, covered, rows in sections(path):
        shift = covered - (start - first).days - days
        for op, number, service, calls in (r[1:] for r in rows["T"]):
            bits = int(rows["C"][int(service)][1], 16) >> shift & (1 << days) - 1
            stops = [c.split(",") for c in calls.split(";")]
            found |= {(rows["V"][int(op)][1], number, bits, tuple((rows["S"][int(c[0])][1], *c[1:]) for c in stops))} if bits else set()
        found |= {tuple(v[1:4]) for v in rows["V"]}
    return found


def news(old, new):
    """False when the new file only repeats the old one. Every week it is replaced anyway, because it reaches further ahead."""
    first = sections(old)[0][0]
    return (TODAY - first).days >= 7 or content(old, TODAY, 300) != content(new, TODAY, 300)


def jumps(path):
    """Stations where trains would arrive faster than any train: the code of another station was taken for theirs. Station -> trains."""
    found = collections.Counter()
    for _, _, rows in sections(path):
        for r in rows["T"]:
            calls = [c.split(",") for c in r[4].split(";")]
            calls = [(rows["S"][int(c[0])], int(c[1]), int(c[-1])) for c in calls]
            calls = [(x[2], float(x[3]), float(x[4]), a, d) for x, a, d in calls if x[3]]

            def impossible(a, b):
                km = 111.32 * math.hypot(a[1] - b[1], (a[2] - b[2]) * math.cos(math.radians(a[1])))
                return km > 12 and km > 330 * max(b[3] - a[4], 2) / 120

            for i, here in enumerate(calls):
                sides = [impossible(*pair) for pair in ([(calls[i - 1], here)] if i else []) + ([(here, calls[i + 1])] if i + 1 < len(calls) else [])]
                if sides and all(sides):
                    found[here[0]] += 1
    return found


def problems(old, new):
    """An operator must not vanish or lose more than half of its trains while its old timetable is still valid."""
    out = []
    for key, (name, until, trains) in old.items():
        if until < str(TODAY + dt.timedelta(7)):
            continue
        if key not in new:
            out.append(f"{name} disappeared, but its old timetable is valid until {until}")
        elif new[key][2] < trains / 2:
            out.append(f"{name} has {new[key][2]} trains in the next week instead of {trains}")
    return out


def main():
    if "--offline" not in sys.argv:
        download()
    made = {name: RAW / name.replace(".tsv", ".new.tsv") for name in ("timetable.tsv", "network.tsv")}
    print(subprocess.run([sys.executable, "-X", "utf8", HERE / "build_timetable.py", RAW, made["timetable.tsv"]], capture_output=True, check=True, encoding="utf-8").stdout)
    ready = []
    for name, fresh in made.items():
        asset = ASSETS / name
        old, new = summary(asset) if asset.exists() else {}, summary(fresh)
        wrong = problems(old, new)
        strange = jumps(fresh)
        if strange:
            print("STATIONS IN THE WRONG PLACE, or trains that jump:", dict(strange.most_common(20)))
        if sum(strange.values()) > 20:
            wrong.append(f"{sum(strange.values())} trains jump to a station that is too far")
        for line in wrong:
            print("NOT REPLACED:", line)
        if wrong:
            sys.exit(1)
        for key, (operator, until, trains) in new.items():
            before = old.get(key)
            note = "  EXPIRES SOON, nothing newer is published" if until < str(TODAY + dt.timedelta(30)) else ""
            print(f"{operator:26} until {until}  {trains:6} trains in 7 days" + (f" (before {before[2]}, until {before[1]})" if before else "  (new)") + note)
        if asset.exists() and not news(asset, fresh):
            print(f"{name}: nothing new, it stays as it is.")
        else:
            ready.append((fresh, asset))
    for fresh, asset in ready:
        # The two folders can be on different disks, and the app must never find half a file.
        part = asset.with_name(asset.name + ".part")
        shutil.copyfile(fresh, part)
        os.replace(part, asset)
        print(f"{asset.name}: replaced.")


if __name__ == "__main__":
    main()
