"""
Zonalarm: waarschuwt als je panelen enkele zonnige dagen na elkaar te weinig opbrengen.

Elke ochtend vergelijkt Kwartiermeester de afgelopen dagen met de (ruwe) zonnevoorspelling van de avond ervoor.
Alleen zonnige dagen tellen: op een grijze dag zit de voorspelling er vaak ver naast, en dat zegt niets over je
panelen. Omdat een voorspelling ook structureel te hoog of te laag kan zijn (helling, schaduw), is de norm niet
100 %, maar wat jouw panelen op je vorige zonnige dagen haalden.

Uren waarin de opbrengst niets zegt tellen niet mee: omvormer begrensd bij een negatieve prijs, geen meting, add-on uit.
"""
import logging
import statistics
import time
from datetime import datetime, timedelta

log = logging.getLogger("capaciteit")

VANAF_UUR = 8          # 's ochtends nakijken: dan is het licht en kan je meteen gaan kijken
ZONNIG_DEEL = 0.6      # zonnig = minstens zoveel van de beste voorspelling van de laatste 3 weken
ZONNIG_MIN_KWH = 2.0
ZONNIG_MIN_RECORD = 0.08  # en minstens zoveel van je beste dag van het jaar (anders telt een donkere decemberdag mee)
VENSTER_DAGEN = 21
NORM_DAGEN = 15        # norm = mediaan van zoveel vorige zonnige dagen …
NORM_MIN = 5           # … en minstens zoveel zijn er nodig
# (onder dit deel van de norm, zoveel zonnige dagen na elkaar): hoe erger, hoe sneller we waarschuwen
BIJNA_NIETS = (0.15, 2)
GRENZEN = (BIJNA_NIETS, (0.65, 4), (0.75, 6))
GOEDE_DAG = 0.75       # haalde een dag ertussen dit deel van wat een zonnige dag geeft, dan ligt het aan het weer
HERSTELD = 0.85
MIN_BRUIKBAAR = 0.6    # zoveel van de voorspelde dag moet in bruikbare uren vallen
STAPPEN = [
    "Kijk in de app van je omvormer (bij Huawei: FusionSolar) of er een alarm staat, en of elke string (rij panelen) stroom levert.",
    "Kijk in de zekeringkast of de automaat en de differentieel van de omvormer nog aan staan.",
    "Ligt er sneeuw of veel vuil op de panelen, of is er nieuwe schaduw, bv. van een boom of een werf?",
    "Valt de omvormer vooral op zonnige middagen uit? Dan kan de netspanning te hoog zijn. Dat meld je aan je netbeheerder.",
    "Toont de app wel een normale opbrengst, dan klopt de meting niet: kijk de sensoren na bij Instellingen → Meters.",
    "Vind je niets, bel dan je installateur.",
]


def _kwh(v):
    return f"{v:.{1 if v < 10 else 0}f}".replace(".", ",")


def _dag(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _min_dagen(dag, n):
    return (datetime.strptime(dag, "%Y-%m-%d") - timedelta(days=n)).strftime("%Y-%m-%d")


class ZonAlarmMixin:
    def _zonalarm_init(self):
        self.za_dagen = {}      # dag → [voorspeld hele dag, voorspeld in bruikbare uren, echt in die uren]
        self.za_alarm = None    # {"sinds", "norm", "pct", "gemist", "dagen", "echt", "normaal"}
        self.za_vanaf = ""      # oudere dagen niet meer gebruiken (na "Dit is normaal")
        self.za_start = ""      # eerste dag dat blinde kwartieren gemerkt werden
        self.za_info = {}
        self._za_klaar = None   # dag waarop we al nakeken

    def _zonalarm_state(self):
        return {"dagen": self.za_dagen, "alarm": self.za_alarm, "vanaf": self.za_vanaf, "start": self.za_start,
                "info": self.za_info}

    def _zonalarm_herstel(self, st):
        st = st if isinstance(st, dict) else {}
        self.za_dagen = {k: v for k, v in (st.get("dagen") or {}).items() if isinstance(v, list) and len(v) == 3}
        self.za_alarm = st.get("alarm") or None
        self.za_vanaf = st.get("vanaf") or ""
        self.za_start = st.get("start") or ""
        self.za_info = st.get("info") or {}

    def zon_blind(self):
        """Zegt de opbrengst nu niets over de panelen? (omvormer begrensd, of geen meting)"""
        if self.omvormer_beperkt:
            return True
        return bool(self.settings.get("entiteit_pv")) and self.pv_leeg and not self.tellers_actief().get("zon")

    # ------------------------------------------------------------- elke ochtend
    def _zonalarm_controle(self, nu):
        d = datetime.fromtimestamp(nu)
        vandaag = _dag(nu)
        self.za_start = self.za_start or (d + timedelta(days=1)).strftime("%Y-%m-%d")
        if not self.settings.get("zon_alarm", True):
            self.za_alarm, self.za_info, self._za_klaar = None, {}, None
            return
        # Niet tijdens de stille uren: staan meldingen dan op 'geen', dan zou je deze missen.
        if self._za_klaar == vandaag or d.hour < VANAF_UUR or (d.hour < 12 and self._stil_nu(nu)):
            return
        self._za_klaar = vandaag
        self._zonalarm_dagen(vandaag)
        self._zonalarm_oordeel(vandaag)

    def _zonalarm_dagen(self, vandaag):
        """Vult de dagen aan die nog niet vergeleken zijn (na een update ook de dagen van voordien)."""
        open_ = sorted(k for k in set(self.zon_voorspeld) | set(self.zon_voorspeld_uur)
                       if k < vandaag and k not in self.za_dagen and k >= self.za_vanaf)
        if open_:
            begin = datetime.strptime(open_[0], "%Y-%m-%d").timestamp()
            s = self.settings
            neg = s["neg_drempel"] if s.get("neg_actief") and s.get("neg_omvormer_beperken") else None
            per = {}   # dag → uur → [aantal goede kwartieren, kWh]
            for r in self.db.details(begin):
                if "z" not in r:
                    continue
                t = datetime.fromtimestamp(r["ts"])
                u = per.setdefault(t.strftime("%Y-%m-%d"), {}).setdefault(t.hour, [0, 0.0])
                u[1] += r["z"]
                if not r.get("zb") and not (neg is not None and r.get("e") is not None and r["e"] < neg):
                    u[0] += 1
            for dag in open_:
                x = self._zonalarm_dag(dag, per.get(dag) or {})
                if x:
                    self.za_dagen[dag] = x
        grens = _min_dagen(vandaag, 200)
        self.za_dagen = {k: v for k, v in self.za_dagen.items() if k >= grens}

    def _zonalarm_dag(self, dag, uren):
        goed = {u for u, (n, _) in uren.items() if n >= 4}
        per_uur = {int(u): v for u, v in (self.zon_voorspeld_uur.get(dag) or {}).items()}
        totaal = self.zon_voorspeld.get(dag)
        if per_uur:
            som = sum(per_uur.values())
            v = sum(w for u, w in per_uur.items() if u in goed)
            if som <= 0 or v < som * MIN_BRUIKBAAR:
                return None
            e = sum(uren[u][1] for u in per_uur if u in goed)
            totaal = som if totaal is None else totaal
        else:
            # Alleen een dagtotaal: dan moet het zonnige deel van de dag volledig gemeten zijn
            if not totaal or not set(range(9, 17)) <= goed:
                return None
            v, e = totaal, sum(x[1] for x in uren.values())
        if dag < self.za_start and e < v * 0.05:
            return None  # van voor deze versie: niet te zien of de panelen stil lagen of de meting
        return [round(totaal, 2), round(v, 2), round(e, 2)]

    def _zonnige_dagen(self, vandaag):
        """[(dag, voorspeld, echt)] van de zonnige, bruikbare dagen."""
        totaal = {**{k: v[0] for k, v in self.za_dagen.items()}, **self.zon_voorspeld}
        try:
            record = max((x.get("zon_kwh") or 0.0 for x in self.db.kosten_dagen(_min_dagen(vandaag, 365))), default=0.0)
        except Exception:  # noqa: BLE001
            record = 0.0
        minst = max(ZONNIG_MIN_KWH, record * ZONNIG_MIN_RECORD)
        uit = []
        for dag, (tot, v, e) in sorted(self.za_dagen.items()):
            if dag < self.za_vanaf or dag >= vandaag or tot < minst or v <= 0:
                continue
            van = _min_dagen(dag, VENSTER_DAGEN)
            buren = [w for k, w in totaal.items() if van <= k <= dag]
            if len(buren) >= 7 and tot >= ZONNIG_DEEL * max(buren):
                uit.append((dag, v, e))
        return uit

    @staticmethod
    def _norm(zonnig):
        """Wat je panelen normaal halen t.o.v. de voorspelling, of None als dat nog niet geweten is."""
        r = [e / v for _, v, e in zonnig[-NORM_DAGEN:]]
        norm = statistics.median(r) if len(r) >= NORM_MIN else None
        return norm if norm and norm >= 0.2 else None

    def _goede_dag(self, reeks, norm):
        """Brachten de panelen in die periode toch eens ongeveer een volle zonnige dag op? Defecte panelen kunnen dat
        niet, een dag die bewolkter of zonniger was dan voorspeld wel."""
        zonnig = max(v for _, v, _ in reeks) * norm
        return any(x[2] >= GOEDE_DAG * zonnig for k, x in self.za_dagen.items() if k >= reeks[0][0])

    def _zonalarm_oordeel(self, vandaag):
        zonnig = self._zonnige_dagen(vandaag)
        a = self.za_alarm
        if a:
            na = [x for x in zonnig if x[0] >= a["sinds"]]
            if na and na[-1][2] / na[-1][1] >= HERSTELD * (a["norm"] or 1.0):
                self._zonalarm_hersteld(na[-1][0])
            else:
                self._zonalarm_tellen(a, na)
        else:
            recent = [x for x in zonnig if x[0] >= _min_dagen(vandaag, VENSTER_DAGEN)]
            for grens, n in GRENZEN:
                norm = self._norm(zonnig[:-n])
                if len(recent) < n or (norm is None and (grens, n) != BIJNA_NIETS):
                    continue
                if all(e < grens * (norm or 1.0) * v for _, v, e in recent[-n:]) and not self._goede_dag(recent[-n:], norm or 1.0):
                    a = self.za_alarm = {"sinds": recent[-n][0], "norm": norm}
                    self._zonalarm_tellen(a, recent[-n:])
                    self._zonalarm_melden(a)
                    break
        norm = self.za_alarm["norm"] if self.za_alarm else self._norm(zonnig)
        laatst = zonnig[-1] if zonnig else None
        self.za_info = {"zonnig": len(zonnig), "nodig": max(NORM_MIN - len(zonnig), 0), "norm": norm and round(norm, 2),
                        "laatst": laatst and {"dag": laatst[0], "pct": round(laatst[2] / laatst[1] / norm * 100) if norm else None}}

    def _zonalarm_tellen(self, a, na):
        """Hoeveel minder dan normaal, op de zonnige dagen en in totaal sinds het begin?"""
        norm = a["norm"] or 1.0
        if na:
            a.update(dagen=len(na), echt=round(sum(x[2] for x in na), 1), normaal=round(sum(x[1] for x in na) * norm, 1))
            a["pct"] = round(a["echt"] / a["normaal"] * 100) if a["normaal"] else 0
        a["gemist"] = round(max(sum(v * norm - e for k, (_, v, e) in self.za_dagen.items() if k >= a["sinds"]), 0.0), 1)

    def _zonalarm_melden(self, a):
        self.gebeurtenis(f"Zonnepanelen: de laatste {a['dagen']} zonnige dagen maar {a['pct']} % van normaal")
        self.melding("problemen", "☀️ Je panelen brengen te weinig op",
                     f"De laatste {a['dagen']} zonnige dagen: {_kwh(a['echt'])} kWh, normaal is dat ± {_kwh(a['normaal'])} kWh "
                     f"({a['pct']} %). Kijk in de app van je omvormer of er een alarm staat. "
                     "Wat je nog kan nakijken, staat op het Overzicht.", wacht_s=0)

    def _zonalarm_hersteld(self, dag):
        sinds = self.za_alarm["sinds"]
        # De dagen van het defect vergeten: anders rekent de bijgestelde voorspelling nog weken met te weinig zon.
        for bron in (self.zon_voorspeld, self.zon_voorspeld_uur, self.za_dagen):
            for k in [k for k in bron if sinds <= k < dag]:
                del bron[k]
        self._zonalarm_opnieuw_leren()
        self.za_alarm = None
        self.gebeurtenis("Zonnepanelen: brengen weer normaal op")
        self.melding("problemen", "✅ Je panelen brengen weer normaal op",
                     "De laatste zonnige dag was de opbrengst weer zoals verwacht. Je hoeft niets meer te doen.", wacht_s=0)

    def _zonalarm_opnieuw_leren(self):
        self._zonf_cache = (0.0, 1.0, None)
        self._zonu_cache = (0.0, None)

    def zonalarm_normaal(self):
        """Knop 'Dit is normaal': de lagere opbrengst wordt de nieuwe norm (bv. minder panelen of blijvende schaduw)."""
        with self.lock:
            if self.za_alarm:
                self.za_vanaf = self.za_alarm["sinds"]
                self.za_dagen = {k: v for k, v in self.za_dagen.items() if k >= self.za_vanaf}
                self.za_alarm = None
                self.za_info = {}
                n = len(self._zonnige_dagen(_dag(time.time())))
                self.za_info = {"zonnig": n, "nodig": max(NORM_MIN - n, 0), "norm": None, "laatst": None}
                self.gebeurtenis("Zonnepanelen: lagere opbrengst aanvaard als nieuwe norm")
                self._bewaar_state()
            return self.zonalarm_status()

    def zonalarm_status(self):
        a = self.za_alarm
        return {"aan": bool(self.settings.get("zon_alarm", True)), "alarm": {**a, "stappen": STAPPEN} if a else None, **self.za_info}
