"""Build the timetable carried by the app for operators that ViaggiaTreno does not cover, and for trains to other countries.

Usage: python tools/build_timetable.py C:/dev/app_treni/raw [output file]
tools/update_timetable.py downloads the sources, runs this script and checks the result.
Reads the official NeTEx files (raw/netex/*.gz, National Access Point), the GTFS of Trentino Trasporti
(raw/gtfs/TRENTINO_X.zip), the EAV station page (raw/ops/eav_home.html) and the GTFS of the neighbouring railways:
  raw/gtfs/OBB.zip   https://data.oebb.at/de/datensaetze~soll-fahrplan-gtfs~            (CC BY 4.0)
  raw/gtfs/SBB.zip   https://opendata.swiss/en/dataset/timetable-2027-gtfs2020           (source must be named)
  raw/gtfs/SNCF.zip  https://transport.data.gouv.fr/datasets/horaires-sncf              (ODbL)
  raw/gtfs/TIF.zip   https://transport.data.gouv.fr/datasets/horaires-des-trains-trenitalia-france (Licence Ouverte 2.0)
  raw/gtfs/SI.zip    Slovenian national access point, republished by derp-si              (CC BY-SA 4.0)
Writes app/src/main/assets/timetable.tsv, or the given file. Expired sources are refused, only trains are kept.

The output is a collection of independent sections, one for each source, because their licences are different.
Lines of the output, separated by tabs:
  D first day, days covered, source, licence        opens a section: the positions below count from here
  V operator key, name, last valid day, "abroad"    one per operator, referred to by position. The last field is set for
                                                    railways of other countries, whose trains can be run by somebody else in Italy
  S station id, name, lat, lon, EAV board code      one per station, referred to by position. An id that starts with an
                                                    operator key and "-" is a station missing from stations.tsv,
                                                    one that starts with "X-" is in another country
  C days of service, hexadecimal, first bit = day in the D line
  T operator, category|number, service, stops       the number is empty when the source does not give it (Trenitalia France);
                                                    a stop is "station,arrival,departure" in half minutes
"""
import collections, csv, datetime as dt, difflib, gzip, html, io, itertools, json, math, pathlib, re, sys, unicodedata, zipfile, zoneinfo

RAW = pathlib.Path(sys.argv[1])
HERE = pathlib.Path(__file__).resolve().parent
# In the public repository that updates the timetable all the files are in one folder.
ASSETS = HERE if (HERE / "stations.tsv").exists() else HERE.parent / "app/src/main/assets"
TODAY = dt.date.today()
LAST = TODAY + dt.timedelta(372)
OUT = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else ASSETS / "timetable.tsv"
# The big railways: the boards get them from ViaggiaTreno, so they are in a file of their own, read only to search a journey.
NETWORK = OUT.with_name(OUT.name.replace("timetable", "network"))
DAYS = (LAST - TODAY).days + 1
# file, operator name, transport modes kept, line name filter
NETEX = [("ITALO", "Italo", ("rail",), None), ("EAV", "EAV", ("rail",), None), ("FNB", "Ferrotramviaria", ("rail",), None),
         ("FDG", "Ferrovie del Gargano", ("rail",), None), ("FAL", "Ferrovie Appulo Lucane", ("rail",), None),
         ("ARST", "ARST", ("rail",), None), ("TUA", "TUA", ("rail",), None), ("AMT", "AMT Genova", ("rail", "tram"), "casella")]


# Stations written differently in the EAV timetable and on its boards, checked by hand: timetable name -> board id.
EAV_BOARDS = {"s valentino torio": "24", "s leonardo": "17", "madonna dellarco": "11", "pollena trocchia": "9", "s g nni a teduccio": "5",
              "miglio d oro": "32", "torre a ta oplonti": "41", "boscotrecase": "42", "s pietro": "47", "castellammare": "53",
              "pompei villa misteri": "49", "s vitaliano": "75", "napoli p garibaldi": "3", "casoria volla": "70"}


# The same station under another name or with imprecise coordinates, checked by hand: source name -> name in stations.tsv.
SAME = {"Padua": "Padova", "Reggio Emilia AV": "Reggio Emilia AV Mediopadana", "Vallo della Lucania": "Vallo della Lucania-Castelnuovo",
        # Between one and three kilometres apart in the Swiss file.
        "Travedona-Biandronno": "Travedona Biandronno", "Cantello Gaggiolo": "Cantello Gaggiolo", "Malpensa Aeroporto T2": "Malpensa Aeroporto Terminal 2",
        "Maccagno": "Maccagno", "Colmegna": "Colmegna", "Pino-Tronzano": "Pino Tronzano",
        # Our coordinates are five kilometres off.
        "Modane": "Modane"}
BUS = re.compile(r"\bBUS\b", re.I)


def tag(name):
    return re.compile(rf"<{name}[ >].*?</{name}>", re.S)


def text(xml, name):
    m = re.search(rf"<{name}(?: [^>]*)?>(.*?)</{name}>", xml, re.S)
    return html.unescape(m[1]).strip() if m else ""


def ref(xml, name):
    m = re.search(rf'<{name}\b[^>]*\bref="([^"]*)"', xml)
    return m[1] if m else ""


def ident(xml):
    return re.search(r'\bid="([^"]*)"', xml)[1]


def halves(clock, offset):
    h, m, s = map(int, clock.split(":"))
    return (int(offset or 0) * 86400 + h * 3600 + m * 60 + s + 15) // 30


def forward(stops):
    """Times must grow. Some files forget to say that a train passes midnight; anything else is an error we cannot repair."""
    out, last, days = [], None, 0
    for place, a, d in stops:
        times = []
        for t in (a, d):
            if last is not None and t + days < last - 12 * 120:
                days += 24 * 120
            if last is not None and t + days < last:
                return None
            last = t + days
            times.append(last)
        out.append((place, *times))
    return out


def day(value):
    return dt.date.fromisoformat(value[:10])


def read_netex(name, modes, wanted):
    """Yields (number, service days, [(stop id, arrival, departure)]) and returns the stops it saw."""
    data = gzip.open(RAW / "netex" / f"{name}.gz").read().decode("utf-8", "replace")
    lines = {ident(x): x for x in tag("Line").findall(data)}
    category = {text(x, "PrivateCode"): text(x, "ShortName") for x in lines.values()}
    places = {}
    for x in tag("StopPlace").findall(data):
        label = text(x, "Name")
        if label == text(x, "PrivateCode") or label.isdigit():
            label = text(x, "ShortName") or label
        places[ident(x)] = (label, float(text(x, "Latitude") or 0), float(text(x, "Longitude") or 0))
    place_of = {ref(x, "ScheduledStopPointRef"): ref(x, "StopPlaceRef") for x in tag("PassengerStopAssignment").findall(data)}
    point, line_of, order = {}, {}, {}
    for x in tag("ServiceJourneyPattern").findall(data):
        line_of[ident(x)] = ref(x, "LineRef")
        for p in tag("StopPointInJourneyPattern").findall(x):
            point[ident(p)] = ref(p, "ScheduledStopPointRef")
            order[ident(p)] = int(re.search(r'\border="(\d+)"', p)[1])
    periods = {}
    for x in tag("UicOperatingPeriod").findall(data):
        start, bits = day(text(x, "FromDate")), text(x, "ValidDayBits")
        periods[ident(x)] = {start + dt.timedelta(i) for i, b in enumerate(bits) if b == "1"}
    service = collections.defaultdict(set)
    for x in tag("DayTypeAssignment").findall(data):
        service[ref(x, "DayTypeRef")] |= periods.get(ref(x, "OperatingPeriodRef"), set())
    trips = []
    for x in tag("ServiceJourney").findall(data):
        if text(x, "TransportMode") not in modes:
            continue
        if wanted and wanted not in text(lines.get(line_of.get(ref(x, "ServiceJourneyPatternRef")) or ref(x, "LineRef"), ""), "Name").lower():
            continue
        days = set().union(*(service[d] for d in re.findall(r'<DayTypeRef\b[^>]*\bref="([^"]*)"', x)))
        valid = re.search(r"<ValidBetween>.*?</ValidBetween>", x, re.S)
        if valid:
            a, b = day(text(valid[0], "FromDate")), text(valid[0], "ToDate")
            days = {d for d in days if a <= d and (not b or d <= day(b))}
        number = text(x, "Name")
        if name == "TRENITALIA":
            # "...:10083_0_1-10201-...": 10083 is the line, that is the category.
            number = f'{category[re.search(r":(\d+)_", ident(x))[1]]}|{number}'
        if name == "ITALO":
            # The number is in the identifier: "9907--2-1-1-1" is a train, while "8986-9959--1-1-1-1" and "1012-9950--..."
            # are connections sold as one journey, made of trains (and buses) that are already listed on their own.
            single = re.match(r".*:(\d+)--", ident(x))
            if not single:
                continue
            number = single[1]
        stops = []
        # In the Italo file the stops are sorted as text: 1, 10, 11, 2...
        for p in sorted(tag("TimetabledPassingTime").findall(x), key=lambda p: order[ref(p, "StopPointInJourneyPatternRef")]):
            arr, dep = text(p, "ArrivalTime"), text(p, "DepartureTime")
            a = halves(arr, text(p, "ArrivalDayOffset")) if arr else None
            d = halves(dep, text(p, "DepartureDayOffset")) if dep else None
            stops.append((place_of[point[ref(p, "StopPointInJourneyPatternRef")]], a if a is not None else d, d if d is not None else a))
        trips.append((number if re.search(r"\d", number) else "", days, stops))
    return places, trips


def gtfs(name):
    z = zipfile.ZipFile(RAW / "gtfs" / f"{name}.zip")
    return z, lambda n: csv.DictReader(io.TextIOWrapper(z.open(n), "utf-8-sig"))


def gtfs_days(z, rows):
    parse = lambda s: dt.date(int(s[:4]), int(s[4:6]), int(s[6:]))
    service = collections.defaultdict(set)
    week = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    if "calendar.txt" in z.namelist():
        for c in rows("calendar.txt"):
            d, end = parse(c["start_date"]), parse(c["end_date"])
            while d <= end:
                if c[week[d.weekday()]] == "1":
                    service[c["service_id"]].add(d)
                d += dt.timedelta(1)
    for c in rows("calendar_dates.txt"):
        (service[c["service_id"]].add if c["exception_type"] == "1" else service[c["service_id"]].discard)(parse(c["date"]))
    return service


def gtfs_calls(z, trips):
    """Stops of the wanted trips, in order. The Swiss file has 30 million lines: no dictionaries here."""
    calls = collections.defaultdict(list)
    reader = csv.reader(io.TextIOWrapper(z.open("stop_times.txt"), "utf-8-sig"))
    head = next(reader)
    t, s, n, a, d = (head.index(c) for c in ("trip_id", "stop_id", "stop_sequence", "arrival_time", "departure_time"))
    for row in reader:
        if row[t] in trips:
            calls[row[t]].append((int(row[n]), row[s], row[a], row[d]))
    return {k: [(s, halves(a, 0), halves(d, 0)) for _, s, a, d in sorted(v)] for k, v in calls.items()}


def read_trenitalia():
    """The category is in the line, and the last digits of the stations are the code of ViaggiaTreno."""
    places, trips = read_netex("TRENITALIA", ("rail",), None)
    code = lambda p: "S" + p[-5:] if p.rsplit(":", 1)[-1].startswith("830") else p
    return {code(p): x for p, x in places.items()}, [(number, days, [(code(p), a, d) for p, a, d in stops]) for number, days, stops in trips]


def read_trenord():
    z, rows = gtfs("TRENORD")
    rail = {r["route_id"]: r["route_short_name"] for r in rows("routes.txt") if r["route_type"] == "2"}
    trips = {t["trip_id"]: t for t in rows("trips.txt") if t["route_id"] in rail}
    service, calls = gtfs_days(z, rows), gtfs_calls(z, trips)
    places = {s["stop_id"]: (s["stop_name"], float(s["stop_lat"] or 0), float(s["stop_lon"] or 0)) for s in rows("stops.txt")}
    return places, [(f'{rail[t["route_id"]]}|{t["trip_short_name"].split(" - ")[-1]}', service[t["service_id"]], calls[i]) for i, t in trips.items() if i in calls]


def read_trentino():
    z, rows = gtfs("TRENTINO_X")
    rail = {r["route_id"] for r in rows("routes.txt") if r["route_type"] == "2"}
    trips = {t["trip_id"]: t for t in rows("trips.txt") if t["route_id"] in rail}
    service, calls = gtfs_days(z, rows), gtfs_calls(z, trips)
    places = {s["stop_id"]: (s["stop_name"], float(s["stop_lat"]), float(s["stop_lon"])) for s in rows("stops.txt")}
    return places, [(t.get("trip_short_name") or "", service[t["service_id"]], calls[k]) for k, t in trips.items()]


# Stations of the Vigezzo railway on the Italian side. The Swiss file calls Domodossola "Domodossola (I)".
VIGEZZO = {"creggio", "trontano", "verigo", "marone", "coimo", "druogno", "s maria maggiore", "buttogno", "zornasco", "malesco",
           "villette", "re", "folsogno dissimo", "isella olgia", "isella", "olgia", "gagnone orcesco", "masera", "domodossola"}
FOREIGN = {"Turin Porta Susa": "Torino Porta Susa"}
# These have their own tracks and stations: no Italian board shows them, so they are treated like our local railways.
OWN_TRACKS = {"FART", "RHB"}
# file -> agency -> (operator key, name)
ABROAD = {
    "OBB": {"01": ("OBB", "ÖBB")},
    "SBB": {"11": ("SBB", "SBB"), "33": ("BLS", "BLS"), "49": ("FART", "Vigezzina-Centovalli"), "72": ("RHB", "Ferrovia Retica")},
    "SNCF": {"1187": ("SNCF", "SNCF"), "5111": ("SNCF", "SNCF")},
    "TIF": {"TI": ("TIF", "Trenitalia France")},
    # The Austrian trains of this file never reach Italy. The short hops to Villa Opicina and Gorizia are listed under both railways.
    "SI": {"1161": ("SZ", "Slovenske železnice"), "INTL-TRENITALIA": ("SZTI", "Trenitalia")},
}
NAP, TRENITALIA, TRENORD = "Punto di accesso nazionale (CCISS)", "Trenitalia, punto di accesso nazionale (CCISS)", "Trenord, dati.lombardia.it"
TRENTINO = "Trentino Trasporti"
LICENCES = {
    "OBB": ("ÖBB-Personenverkehr AG, data.oebb.at", "CC BY 4.0"),
    "SBB": ("opentransportdata.swiss", "uso libero con citazione della fonte"),
    "SNCF": ("SNCF, transport.data.gouv.fr", "ODbL 1.0"),
    "TIF": ("Trenitalia France, transport.data.gouv.fr", "Licence Ouverte 2.0"),
    "SI": ("DUJPP, nap.si, con aggiunte di derp-si", "CC BY-SA 4.0"),
}
# In our list because they have an Italian board, but they are in Switzerland and France.
ACROSS = {"Chiasso", "Modane"}


def from_utc(days, stops):
    """The file of Trenitalia France is in UTC: the same train is one hour later on our clocks in winter, two in summer."""
    groups = collections.defaultdict(set)
    for d in days:
        noon = dt.datetime(d.year, d.month, d.day, 12, tzinfo=dt.timezone.utc)
        groups[int(noon.astimezone(zoneinfo.ZoneInfo("Europe/Rome")).utcoffset().total_seconds()) // 30].add(d)
    return [(g, [(p, a + shift, d + shift) for p, a, d in stops]) for shift, g in groups.items()]


def join(trips):
    """The Austrian file cuts a train at the border: "RJX 131" is Wien-Tarvisio and, on another line, Tarvisio-Venezia.

    Two parts are one train when they have the same number and the second leaves from where the first arrives, within an hour.
    """
    day = 24 * 120
    done = []
    same = lambda t: (t[0], t[1])
    for (operator, number), group in itertools.groupby(sorted(trips, key=same), key=same):
        parts = [[number, category, set(days), stops] for _, _, category, days, stops in group]
        again = True
        while again:
            again = False
            for a, b in itertools.permutations(parts, 2):
                if a[3][-1][0] != b[3][0][0]:
                    continue
                for shift in (0, 1):
                    wait = b[3][0][2] + shift * day - a[3][-1][1]
                    both = {d for d in a[2] if d + dt.timedelta(shift) in b[2]}
                    if 0 <= wait <= 120 and both:
                        moved = [(p, x + shift * day, y + shift * day) for p, x, y in b[3]]
                        middle = (a[3][-1][0], a[3][-1][1], moved[0][2])
                        # The category of the longer part: at the border a "REX" becomes "D".
                        parts.append([a[0], max(a, b, key=lambda t: len(t[3]))[1], both, a[3][:-1] + [middle] + moved[1:]])
                        a[2] -= both
                        b[2] -= {d + dt.timedelta(shift) for d in both}
                        again = True
                        break
                if again:
                    break
            parts = [p for p in parts if p[2]]
        done += [(operator, *p) for p in parts]
    return done


def read_abroad(name, known):
    """Trains of another country that call in Italy. Yields one source for each railway."""
    z, rows = gtfs(name)
    agencies = ABROAD[name]
    routes = {r["route_id"]: r for r in rows("routes.txt") if r["agency_id"] in agencies and (r["route_type"] == "2" or 100 <= int(r["route_type"]) < 200)}
    trips = {t["trip_id"]: t for t in rows("trips.txt") if t["route_id"] in routes}
    places, station = {}, {}
    for s in rows("stops.txt"):
        if s["stop_lat"]:
            places[s["stop_id"]] = (s["stop_name"], float(s["stop_lat"]), float(s["stop_lon"]))
    calls = gtfs_calls(z, trips)
    for stop in {c[0] for v in calls.values() for c in v}:
        label, lat, lon = places[stop]
        # "Bologna, Stazione di Bologna Centrale", "Udine stazione", "Domodossola (I)", "Paris Gare de Lyon Hall 1 - 2"
        label = re.sub(r".*, Stazione di | stazione$|\s*\(I\)| Hall \d.*", "", label)
        label = FOREIGN.get(label, label)
        # Stops are platforms: the same station must be one place, or the parts of a train cannot be joined.
        near = match((label, lat, lon), known, 1000) if 35 < lat < 47.2 and 6.5 < lon < 18.6 else None
        station[stop] = near[0] if near else plain(label)
        places[station[stop]] = (near[1], near[2], near[3]) if near else (label, lat, lon)
    ours = {s[0] for s in known}
    if name == "TIF":
        # Its trains from Italy start in Modane, where ViaggiaTreno and this file meet.
        italian = lambda stops: any(places[p][0] == "Modane" for p, _, _ in stops)
    else:
        italian = lambda stops: any(p in ours and places[p][0] not in ACROSS for p, _, _ in stops)
    service = gtfs_days(z, rows)
    found = []
    for k, t in trips.items():
        if k not in calls or len(calls[k]) < 2:
            continue
        route = routes[t["route_id"]]
        stops = [(station[p], a, d) for p, a, d in calls[k]]
        if name == "TIF":
            found += [(agencies[route["agency_id"]], "", "FR", days, shifted) for days, shifted in from_utc(service[t["service_id"]], stops)]
            continue
        words = (t.get("trip_short_name") or (route["route_short_name"] if name == "SI" else t["trip_headsign"])).split()
        category = words[0] if len(words) > 1 else {"641A": "TGV", "C3": "TER"}.get(route["route_short_name"], route["route_short_name"])
        found.append((agencies[route["agency_id"]], words[-1], category, service[t["service_id"]], stops))
    numbers = {(op, n) for op, n, _, _, stops in found if italian(stops)}
    found = [t for t in found if (t[0], t[1]) in numbers]
    # Without a number there is nothing to join by.
    found = [t for t in (found if name == "TIF" else join(found)) if italian(t[4])]
    for op in dict.fromkeys(agencies.values()):
        yield op, places, [(f"{category}|{number}", days, stops) for o, number, category, days, stops in found if o == op]


def plain(name):
    name = unicodedata.normalize("NFD", name.lower())
    name = "".join(c for c in name if not unicodedata.combining(c))
    name = re.sub(r"\bs\b\.?|\bsan(ta|to|t)?\b", "s", re.sub(r"\(.*?\)|\bbus\b", "", name))
    return re.sub(r"[^a-z0-9]+", " ", name).strip()


def metres(a, b):
    k = math.cos(math.radians(a[0]))
    return 111_320 * math.hypot(a[0] - b[0], (a[1] - b[1]) * k)


def match(place, known, reach=300):
    """The station we already have at this place: very near with a word in common, or near with the same name.

    Strict on purpose: Napoli Porta Nolana is 500 metres from Napoli Centrale, and it is another station.
    """
    name, lat, lon = place
    if BUS.search(name) or not lat:
        return None
    if name in SAME:
        return next(s for s in known if s[1] == SAME[name])
    words = {w for w in plain(name).split() if len(w) > 2}
    # "S.Candido" and "San Candido"
    joined = lambda n: plain(n).replace(" ", "")
    best = None
    for s in known:
        if s[2]:
            m = metres((lat, lon), (s[2], s[3]))
            same = joined(name) == joined(s[1])
            if m < reach and same or m < 150 and words & set(plain(s[1]).split()):
                # Bologna Centrale and its underground part have the same coordinates: the busier one is the one people open.
                rank = (m // 50, -s[4])
                if best is None or rank < best[0]:
                    best = (rank, s)
    return best and best[1]


def by_code(code, place, known, by_id):
    """The station of ViaggiaTreno behind the code of a source.

    Trenitalia and Trenord give some codes to another station: S09999 is Brescia for Trenord and Piedimonte Matese for ViaggiaTreno,
    S08412 is Fiumicino Aeroporto for one file and Parco Leonardo for the other. So the name and the position come first.
    """
    joined = lambda n: plain(tidy(n)).replace(" ", "")
    words = lambda n: {w for w in plain(tidy(n)).split() if len(w) > 2}
    name, lat, lon = place
    ours = by_id.get(code)
    if ours is None or joined(ours[1]) == joined(name):
        return ours
    far = lambda s: metres((lat, lon), (s[2], s[3])) if lat and s[2] else None
    away, common = far(ours) or 0, words(name) & words(ours[1])
    if common and far(ours) is not None and away < 300:
        return ours
    named = [s for s in known if joined(s[1]) == joined(name) and (far(s) or 0) < 10_000]
    if len(named) == 1:
        return named[0]
    if common and common == words(name) and away < 10_000:
        return ours
    near = match((tidy(name), lat, lon), known)
    if near:
        return near
    # The same place written in another way, or with positions that are not exact.
    alike = difflib.SequenceMatcher(None, joined(name), joined(ours[1])).ratio() > 0.75
    here = far(ours) is not None and away < 100
    return ours if here or (common or alike) and away < 10_000 else None


def tidy(name):
    name = re.sub(r"\s+", " ", re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", name, flags=re.I).replace("\\", " ")).strip()
    return re.sub(r"[^\W\d_]+", lambda m: m[0].capitalize(), name) if name in (name.upper(), name.lower()) else name


def main():
    known = []
    for row in csv.reader(open(ASSETS / "stations.tsv", encoding="utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE):
        known.append((row[0], row[1], float(row[2] or 0), float(row[3] or 0), int(row[4])))
    by_id = {s[0]: s for s in known}
    national = all((RAW / name).exists() for name in ("ops/eav_home.html", *(f"netex/{name}.gz" for name, *_ in NETEX)))
    page = (RAW / "ops/eav_home.html").read_text(encoding="utf-8") if national else '[{"id":"1","visualizzato":"","descrizione":""}]'
    eav, board_names = {}, {}
    for x in json.loads(re.search(r'\[\{"id":"1".*?\}\]', page, re.S)[0]):
        # A "bivio" is a junction, not a place for passengers.
        if x["visualizzato"].lower() != "true" or x["descrizione"].startswith("BIVIO"):
            continue
        eav.setdefault(plain(x["descrizione"]), f'{x["id"]}:{x.get("touchpoint", "")}')
        board_names[eav[plain(x["descrizione"])]] = tidy(x["descrizione"])
    for name, board in EAV_BOARDS.items() if national else ():
        eav[name] = next(c for c in eav.values() if c.startswith(board + ":"))
    used = set()
    abroad = {op[0] for agencies in ABROAD.values() for op in agencies.values()}
    files, count = {OUT: [], NETWORK: []}, 0

    def keep(title, file=OUT):
        """The section of the timetable in use, moved to today: for a source that has never answered on this computer."""
        nonlocal count
        lines = files[file]
        old = [l.split("\n") for l in re.split(r"\n(?=D\t)", (ASSETS / ("timetable.tsv" if file == OUT else "network.tsv")).read_text(encoding="utf-8").rstrip("\n"))]
        head, *rows = next(s for s in old if s[0].split("\t")[3] == title)
        _, first, days, *rest = head.split("\t")
        lines.append("\t".join(["D", str(TODAY), str(DAYS), *rest]))
        shift = DAYS - int(days) + (TODAY - dt.date.fromisoformat(first)).days
        for row in rows:
            if row.startswith("C\t"):
                bits = int(row[2:], 16)
                bits = (bits << shift if shift >= 0 else bits >> -shift) & (1 << DAYS) - 1
                row = f"C\t{bits:0{(DAYS + 3) // 4}x}"
            count += row.startswith("T\t")
            lines.append(row)
        print(f"KEPT AS IT WAS {title}: made on {first}")

    def section(title, licence, sources, rest=False, file=OUT):
        """One source with its own licence. The positions of operators, stations and services start again from zero in each section."""
        nonlocal count
        lines = files[file]
        operators, stations, services, trips = [], {}, {}, {}
        for key, label, places, found in sources:
            last = max((max(d) for _, d, _ in found if d), default=None)
            if not last or last < TODAY:
                print(f"REFUSED {label}: {len(found)} trains, last day {last}")
                continue
            op, kept, fresh, joined, wrong, moved = len(operators), 0, 0, 0, [], []
            operators.append((key, label, min(last, LAST)))
            index = {}
            for number, days, stops in found:
                bits = 0
                for d in days:
                    if TODAY <= d <= LAST:
                        bits |= 1 << (DAYS - 1 - (d - TODAY).days)
                if not bits or len(stops) < 2:
                    continue
                stops = forward(stops)
                if not stops:
                    wrong.append(number)
                    continue
                calls = []
                for place, a, d in stops:
                    if place not in index:
                        old = by_code(place, places[place], known, by_id) or (None if key in abroad else match(places[place], known))
                        if place in by_id and old != by_id[place]:
                            moved.append(f"{place} {tidy(places[place][0])}: {old[0] + ' ' + old[1] if old else 'new'}, not {by_id[place][1]}")
                        if old:
                            sid, name, lat, lon, _ = old
                            joined += 1
                        else:
                            name, lat, lon = places[place]
                            # Two platforms of the same station can be two places in the source.
                            code = eav.get(plain(name)) if key == "EAV" else None
                            name = board_names[code] if plain(name) in EAV_BOARDS and code else tidy(name)
                            owner = "X" if key in abroad | {"TI", "TN"} and not (key == "FART" and plain(name) in VIGEZZO) else key
                            sid = f"{owner}-{plain(tidy(places[place][0])).replace(' ', '-')}"
                            fresh += sid not in stations
                        code = eav.get(plain(places[place][0]), "") if key == "EAV" else ""
                        if code:
                            used.add(code)
                        if sid not in stations:
                            stations[sid] = [len(stations), sid, name, lat, lon, code]
                        stations[sid][5] = stations[sid][5] or code
                        index[place] = stations[sid][0]
                    calls.append(f"{index[place]},{a},{d}" if a != d else f"{index[place]},{a}")
                if "|" not in number:
                    number = f"{'Italo' if key == 'ITALO' else ''}|{number}"
                t = (op, number, ";".join(calls))
                trips[t] = trips.get(t, 0) | bits
                kept += 1
            print(f"{label}: {kept} of {len(found)} trains, until {last}, stations: {joined} already known, {fresh} new"
                  + (f", refused because they go back in time: {wrong}" if wrong else ""))
            if moved:
                print("   codes that belong to another station:", *moved, sep="\n      ")
        if rest:
            # EAV shows live boards also for stations that its official timetable leaves out, such as Napoli Piazza Garibaldi.
            extra = [c for c in dict.fromkeys(eav.values()) if c not in used]
            for code in extra:
                sid = f"EAV-{plain(board_names[code]).replace(' ', '-')}"
                if sid not in stations:
                    stations[sid] = [len(stations), sid, board_names[code], 0, 0, code]
            print("EAV boards added without a timetable:", ", ".join(board_names[c] for c in extra))
        if not operators:
            return
        for bits in trips.values():
            services.setdefault(bits, len(services))
        lines.append(f"D\t{TODAY}\t{DAYS}\t{title}\t{licence}")
        lines.extend(f"V\t{k}\t{n}\t{d}\t{'abroad' if k in abroad - OWN_TRACKS else ''}" for k, n, d in operators)
        lines.extend(f"S\t{sid}\t{name}\t{f'{lat:.5f}' if lat else ''}\t{f'{lon:.5f}' if lat else ''}\t{code}" for _, sid, name, lat, lon, code in stations.values())
        lines.extend(f"C\t{b:0{(DAYS + 3) // 4}x}" for b in services)
        lines.extend(f"T\t{op}\t{n}\t{services[b]}\t{calls}" for (op, n, calls), b in trips.items())
        count += len(trips)

    if national:
        section(NAP, "nessuna licenza richiesta", [(name, label) + read_netex(name, modes, wanted) for name, label, modes, wanted in NETEX], rest=True)
    else:
        keep(NAP)
    if (RAW / "gtfs/TRENTINO_X.zip").exists():
        section(TRENTINO, "non indicata", [("TT", "Trentino Trasporti") + read_trentino()])
    else:
        keep(TRENTINO)
    for name in ABROAD:
        if (RAW / "gtfs" / f"{name}.zip").exists():
            section(*LICENCES[name], [(*op, places, found) for op, places, found in read_abroad(name, known)])
        else:
            keep(LICENCES[name][0])
    if (RAW / "netex/TRENITALIA.gz").exists():
        section(TRENITALIA, "nessuna licenza richiesta", [("TI", "Trenitalia") + read_trenitalia()], file=NETWORK)
    else:
        keep(TRENITALIA, NETWORK)
    if (RAW / "gtfs/TRENORD.zip").exists():
        section(TRENORD, "CC BY 4.0", [("TN", "Trenord") + read_trenord()], file=NETWORK)
    else:
        keep(TRENORD, NETWORK)
    for file, lines in files.items():
        file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        print(f"{file.name}: {file.stat().st_size / 1e6:.2f} MB, {len(gzip.compress(file.read_bytes())) / 1e6:.2f} MB compressed")
    print(f"{count} trains")


main()
