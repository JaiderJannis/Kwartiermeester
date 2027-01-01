"""Factuurcontrole: de bedragen van je afrekening naast de eigen berekening van Kwartiermeester.

De prijs per kWh wordt opnieuw berekend met de contractformule (kwartierverbruik × EPEX-prijs van dat kwartier), niet
overgenomen uit de bijgehouden dagkosten: pas je de opslag van je contract aan, dan zie je hier meteen of het klopt.
Verbruik komt per dag uit het ingelezen Fluvius-bestand, anders uit de eigen kwartieren, anders uit het dagtotaal.

Een mixin voor de Regelaar in capaciteit.py, net als analyse.py."""
import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime, timedelta

import tarieven

log = logging.getLogger("capaciteit")

KWARTIER = 900
FLUVIUS_MINIMUM_W = 2500
MAX_DAGEN = 800
# Bedragen die je van de factuur overneemt. Een leeg veld (None) wordt niet vergeleken.
VELDEN = {"afname_kwh": (0, 200000), "injectie_kwh": (0, 200000), "energie_eur": (-50000, 50000), "vaste_eur": (0, 5000),
          "injectie_eur": (-50000, 50000), "cap_eur": (0, 20000), "net_eur": (0, 50000), "data_eur": (0, 1000),
          "heffing_eur": (-5000, 50000), "totaal_eur": (-50000, 100000)}
MET_BTW = ("energie_eur", "vaste_eur", "cap_eur", "net_eur", "data_eur", "heffing_eur")  # op teruglevering is er geen btw


def _nl(v, n=2):
    return f"{v:,.{n}f}".replace(",", "_").replace(".", ",").replace("_", ".").replace("-", "−")


def _eur(v):
    return ("− " if v < 0 else "") + "€ " + _nl(abs(v))


def _plus(*delen):
    """Som, of None zodra één deel ontbreekt."""
    return None if any(d is None for d in delen) else sum(delen)


class FactuurMixin:
    def _factuur_init(self):
        self._fact_lock = threading.Lock()       # bestand met facturen
        self._fact_epex = None                   # kwartier -> €/kWh, ook op schijf
        self._fact_epex_lock = threading.Lock()
        self._fact_epex_bezig = False
        self._fact_epex_fout = None
        self._fact_epex_geprobeerd = {}          # maand -> tijdstip van de laatste poging

    # ------------------------------------------------------------- bewaren
    def _factuur_pad(self, naam="facturen.json"):
        return os.path.join(self._data_map(), naam)

    def _factuur_json(self, naam, standaard):
        try:
            with open(self._factuur_pad(naam), encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, type(standaard)) else standaard
        except (OSError, ValueError):
            return standaard

    def _factuur_schrijf(self, naam, data):
        pad = self._factuur_pad(naam)
        with open(pad + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(pad + ".tmp", pad)

    def facturen(self):
        return self._factuur_json("facturen.json", [])

    @staticmethod
    def _factuur_normaliseren(v):
        if not isinstance(v, dict):
            raise ValueError("Geen geldige factuur.")
        uit = {"id": re.sub(r"[^\w-]", "", str(v.get("id") or ""))[:30] or f"f{int(time.time() * 1000)}",
               "naam": str(v.get("naam") or "").strip()[:60], "incl_btw": bool(v.get("incl_btw", True))}
        for k in ("van", "tot"):
            try:
                uit[k] = datetime.strptime(str(v.get(k) or ""), "%Y-%m-%d").strftime("%Y-%m-%d")
            except ValueError:
                raise ValueError("Vul de begin- en einddatum van de afrekening in.") from None
        if uit["tot"] < uit["van"]:
            raise ValueError("De einddatum ligt vóór de begindatum.")
        if uit["tot"] >= datetime.now().strftime("%Y-%m-%d"):
            raise ValueError("De einddatum moet voorbij zijn.")
        if (datetime.strptime(uit["tot"], "%Y-%m-%d") - datetime.strptime(uit["van"], "%Y-%m-%d")).days >= MAX_DAGEN:
            raise ValueError("De periode is te lang: kies hoogstens twee jaar.")
        for k, (lo, hi) in VELDEN.items():
            w = v.get(k)
            if w in (None, ""):
                uit[k] = None
                continue
            try:
                w = float(w)
            except (TypeError, ValueError):
                raise ValueError("Een van de bedragen is geen getal.") from None
            if not math.isfinite(w) or not lo <= w <= hi:
                raise ValueError("Een van de bedragen kan niet kloppen. Kijk de komma's na.")
            uit[k] = round(w, 4)
        if all(uit[k] is None for k in VELDEN):
            raise ValueError("Vul minstens één bedrag of verbruik van je factuur in.")
        return uit

    def factuur_bewaren(self, v):
        f = self._factuur_normaliseren(v)
        with self._fact_lock:
            lijst = [x for x in self.facturen() if x.get("id") != f["id"]] + [f]
            lijst.sort(key=lambda x: (x["tot"], x["van"]))
            self._factuur_schrijf("facturen.json", lijst[-40:])
        self._fact_epex_geprobeerd = {}  # zelf op de knop geduwd: prijzen meteen opnieuw proberen
        return f

    def factuur_verwijderen(self, id_):
        with self._fact_lock:
            self._factuur_schrijf("facturen.json", [x for x in self.facturen() if x.get("id") != id_])

    def facturen_terugzetten(self, lijst):
        goed = []
        for v in lijst if isinstance(lijst, list) else []:
            try:
                goed.append(self._factuur_normaliseren(v))
            except ValueError:
                continue
        if goed:
            with self._fact_lock:
                ids = {x["id"] for x in goed}
                samen = [x for x in self.facturen() if x.get("id") not in ids] + goed
                self._factuur_schrijf("facturen.json", sorted(samen, key=lambda x: (x["tot"], x["van"]))[-40:])

    # ------------------------------------------------------------- oude EPEX-prijzen
    def _factuur_epex(self):
        with self._fact_epex_lock:
            if self._fact_epex is None:
                self._fact_epex = {int(k): v for k, v in self._factuur_json("factuur_epex.json", {}).items()}
            return dict(self._fact_epex)

    def _factuur_epex_ophalen(self, maanden):
        """In een eigen thread: de ontbrekende maanden ophalen en bewaren."""
        try:
            for n, m in enumerate(maanden):
                if n:
                    time.sleep(1)
                self._fact_epex_geprobeerd[m] = time.time()
                van = datetime.strptime(m + "-01", "%Y-%m-%d")
                tot = (van + timedelta(days=32)).replace(day=1)
                nieuw = self.epex_historisch(van.timestamp(), min(tot.timestamp() - 1, time.time()))
                with self._fact_epex_lock:
                    self._fact_epex.update({q: round(p, 5) for q, p in nieuw.items()})
                    self._factuur_schrijf("factuur_epex.json", self._fact_epex)
            self._fact_epex_fout = None
        except Exception as e:  # noqa: BLE001
            self._fact_epex_fout = str(e)
            nu = time.time()
            self._fact_epex_geprobeerd.update({m: nu for m in maanden})
            log.info("Factuurcontrole: oude prijzen niet opgehaald: %s", e)
        finally:
            self._fact_epex_bezig = False

    # ------------------------------------------------------------- eigen berekening
    def _factuur_dagen(self, van, tot, fluvius):
        """Per dag (datum, bron, [(kwartier, afname, injectie, epex of None)]). bron None = geen gegevens."""
        details, kosten = {}, {r["dag"]: r for r in self.db.kosten_dagen(van.strftime("%Y-%m-%d"))}
        eind = tot + timedelta(days=1)
        for r in self.db.details(van.timestamp(), eind.timestamp()):
            if "a" in r:
                details[r["ts"]] = r
        uit, d = [], van
        while d < eind:
            volgende = d + timedelta(days=1)
            kwartieren = range(int(d.timestamp()), int(volgende.timestamp()), KWARTIER)
            n, dag = len(kwartieren), d.strftime("%Y-%m-%d")
            prijs = {q: details[q].get("e") for q in kwartieren if q in details}
            fl = [(q, *fluvius[q], prijs.get(q)) for q in kwartieren if q in fluvius]
            if len(fl) >= 0.95 * n:
                uit.append((d, "fluvius", fl))
            elif len(prijs) >= 0.95 * n:
                uit.append((d, "eigen", [(q, details[q]["a"], details[q].get("i") or 0.0, prijs[q]) for q in prijs]))
            elif (kosten.get(dag) or {}).get("afname_kwh") is not None:
                a, i = kosten[dag]["afname_kwh"] / n, (kosten[dag].get("injectie_kwh") or 0.0) / n
                uit.append((d, "dag", [(q, a, i, prijs.get(q)) for q in kwartieren]))
            else:
                uit.append((d, None, []))
            d = volgende
        return uit

    def _factuur_fluvius(self, van_ts, tot_ts):
        data = self._factuur_json("fluvius.json", {})
        inj = data.get("injectie") or {}
        return {int(q): (v, inj.get(q, 0.0)) for q, v in (data.get("afname") or {}).items() if van_ts <= int(q) < tot_ts}

    def _factuur_cap(self, van, tot, fluvius):
        """Capaciteitstarief over de periode: per maand het gemiddelde van de laatste 12 maandpieken."""
        begin = van.replace(year=van.year - 1, day=1)
        per_kwartier = {r["ts"]: r["gem_w"] for r in self.db.kwartieren(begin.timestamp())}
        per_kwartier.update({q: v[0] * 4000 for q, v in fluvius.items()})
        pieken, aantal = {}, {}
        for q, w in per_kwartier.items():
            m = datetime.fromtimestamp(q).strftime("%Y-%m")
            pieken[m] = max(pieken.get(m, 0), w)
            aantal[m] = aantal.get(m, 0) + 1
        eur = kw_dagen = dagen = jaartarief = 0.0
        zeker = True
        m = van.replace(day=1)
        while m <= tot:
            volgende = (m + timedelta(days=32)).replace(day=1)
            in_maand = (volgende - m).days
            deel = (min(tot + timedelta(days=1), volgende) - max(van, m)).days
            sleutels = [f"{j}-{n:02d}" for j, n in ((m.year - (m.month - k <= 0), (m.month - k - 1) % 12 + 1) for k in range(12))]
            venster = [max(pieken[x], FLUVIUS_MINIMUM_W) for x in sleutels if x in pieken]
            officieel = tarieven.cap_tarief(self.settings.get("netgebied"), m.year)
            tarief = officieel or self.settings.get("cap_tarief") or 0.0
            if not venster or not tarief:
                return None
            # Zonder tarieflijst van dat jaar, of met gaten in de pieken, is dit maar een schatting
            if (self.settings.get("netgebied") and not officieel) or len(venster) < 12 \
                    or any(aantal[x] < 0.9 * 96 * 28 for x in sleutels if x in aantal):
                zeker = False
            kw = sum(venster) / len(venster) / 1000
            eur += kw * tarief / 12 * deel / in_maand
            kw_dagen, dagen, jaartarief = kw_dagen + kw * deel, dagen + deel, jaartarief + tarief * deel
            m = volgende
        return {"eur": eur, "kw": kw_dagen / dagen, "tarief": jaartarief / dagen, "zeker": zeker}

    def _factuur_berekenen(self, van, tot):
        begin = van.replace(year=van.year - 1, day=1)
        fluvius = self._factuur_fluvius(begin.timestamp(), (tot + timedelta(days=1)).timestamp())
        dagen = self._factuur_dagen(van, tot, fluvius)
        epex = self._factuur_epex()
        gebied = self.settings.get("netgebied")
        nodig = set()
        r = dict.fromkeys(("a", "i", "a_prijs", "i_prijs", "ae", "kost", "kost_btw", "opslag", "inj_eur", "vast", "data"), 0.0)
        bronnen = {"fluvius": 0, "eigen": 0, "dag": 0}
        contracten, net, hef = {}, [], []
        for d, bron, kwartieren in dagen:
            c = self.actief_contract((d + timedelta(hours=12)).timestamp()) or self.settings
            contracten[c.get("id")] = c
            r["vast"] += (c.get("vaste_kost") or 0.0) / 365
            r["data"] += tarieven.databeheer(d.year) / 365
            dag_a = sum(k[1] for k in kwartieren)
            net.append((dag_a, tarieven.net_kwh(gebied, d.year)))
            hef.append((dag_a, tarieven.heffing_kwh(d.strftime("%Y-%m-%d"))))
            if not bron:
                continue
            bronnen[bron] += 1
            btw = 1 + c["prijs_btw"] / 100
            for q, a, i, e in kwartieren:
                r["a"] += a
                r["i"] += i
                if e is None:
                    e = epex.get(q)
                if not c.get("inj_actief"):
                    r["inj_eur"] += i * (c.get("inj_vast") or 0.0)
                    r["i_prijs"] += i
                if e is None:
                    nodig.add(datetime.fromtimestamp(q).strftime("%Y-%m"))
                    continue
                r["a_prijs"] += a
                excl = a * (e * c["prijs_vermenigvuldiger"] + c["prijs_opslag"])
                r["kost"] += excl
                r["kost_btw"] += excl * btw
                r["ae"] += a * e * c["prijs_vermenigvuldiger"]
                r["opslag"] += a * c["prijs_opslag"]
                if c.get("inj_actief"):
                    r["inj_eur"] += i * (e * c["inj_factor"] - c["inj_kost"])
                    r["i_prijs"] += i

        def gemiddelde(rij):
            """Gewogen met het verbruik van die dag; zonder metingen telt elke dag even zwaar."""
            if any(t is None for _, t in rij):
                return None
            som = sum(w for w, _ in rij)
            return sum(w * t for w, t in rij) / som if som > 0.01 else sum(t for _, t in rij) / len(rij)
        gemeten = sum(bronnen.values())
        a = r["a_prijs"]
        return {"dagen": len(dagen), "gemeten": gemeten, "bronnen": bronnen, "nodig": nodig,
                "contracten": list(contracten.values()), "afname_kwh": r["a"], "injectie_kwh": r["i"],
                "geprijsd": a / r["a"] if r["a"] > 0.01 else 0.0,
                "prijs_incl": r["kost_btw"] / a if a > 0.01 else None, "prijs_excl": r["kost"] / a if a > 0.01 else None,
                "btw": r["kost_btw"] / r["kost"] if r["kost"] > 0.01 else 1 + self.settings["prijs_btw"] / 100,
                "epex_deel": r["ae"] / a if a > 0.01 else None, "opslag": r["opslag"] / a if a > 0.01 else None,
                "inj_prijs": r["inj_eur"] / r["i_prijs"] if r["i_prijs"] > 0.01 else None,
                "vaste_eur": r["vast"], "data_eur": r["data"], "net": gemiddelde(net), "heffing": gemiddelde(hef),
                "vast_tarief": {"net": len({t for _, t in net}) == 1, "heffing": len({t for _, t in hef}) == 1},
                "cap": self._factuur_cap(van, tot, fluvius)}

    # ------------------------------------------------------------- vergelijken
    def factuur_controle(self, id_):
        f = next((x for x in self.facturen() if x.get("id") == id_), None)
        if not f:
            raise ValueError("Deze factuur bestaat niet meer.")
        van, tot = (datetime.strptime(f[k], "%Y-%m-%d") for k in ("van", "tot"))
        ber = self._factuur_berekenen(van, tot)
        nu = time.time()
        ophalen = sorted(m for m in ber["nodig"] if nu - self._fact_epex_geprobeerd.get(m, 0) > 900)
        with self._fact_epex_lock:
            start = bool(ophalen) and not self._fact_epex_bezig
            if start:
                self._fact_epex_bezig = True
        if start:
            threading.Thread(target=self._factuur_epex_ophalen, args=(ophalen,), daemon=True).start()
        return {"factuur": f, "bezig": bool(ber["nodig"]) and self._fact_epex_bezig,
                "fout": self._fact_epex_fout if ber["nodig"] else None, **self._factuur_vergelijken(f, ber)}

    def _factuur_vergelijken(self, f, b):
        btw, maal = b["btw"], 1.0 if f["incl_btw"] else b["btw"]
        fact = {k: None if f[k] is None else f[k] * (maal if k in MET_BTW else 1.0) for k in VELDEN}  # alles incl. btw
        gemeten = b["gemeten"] / b["dagen"]
        # Kleine gaten rekenen we bij aan het gemiddelde; bij grote gaten geven we geen oordeel meer
        bruikbaar = gemeten >= 0.8 and b["geprijsd"] >= 0.8
        geschat = gemeten < 0.98 or b["geprijsd"] < 0.98 or b["bronnen"]["dag"] > 0.1 * b["dagen"]
        eigen_a = b["afname_kwh"] / gemeten if gemeten else None
        eigen_i = b["injectie_kwh"] / gemeten if gemeten else None
        # De prijs vergelijken we op de kWh van de factuur: een verschil in kWh staat al apart
        kwh_a = fact["afname_kwh"] if fact["afname_kwh"] is not None else eigen_a
        kwh_i = fact["injectie_kwh"] if fact["injectie_kwh"] is not None else eigen_i
        rijen, uitleg = [], []

        def rij(sleutel, naam, eigen, eenheid="€", vast=2.0, rel=0.03, zeker=True, sub=""):
            w = fact.get(sleutel)
            if w is None:
                return None
            status = "onbekend"
            if eigen is not None and zeker:
                status = "ok" if abs(w - eigen) <= max(vast, rel * abs(eigen)) else "anders"
            rijen.append({"sleutel": sleutel, "naam": naam, "factuur": round(w, 2), "eigen": None if eigen is None else round(eigen, 2),
                          "verschil": None if eigen is None else round(w - eigen, 2), "eenheid": eenheid, "status": status, "sub": sub})
            return status

        ruim = 0.05 if geschat else 0.0
        bron = ("Fluvius" if b["bronnen"]["fluvius"] >= 0.9 * b["gemeten"] else
                "eigen meting" if not b["bronnen"]["fluvius"] else "Fluvius en eigen meting") if b["gemeten"] else ""
        st_a = rij("afname_kwh", "Van het net", eigen_a, "kWh", 5, 0.02 + ruim, gemeten >= 0.8, bron)
        st_i = rij("injectie_kwh", "Teruggeleverd", eigen_i, "kWh", 5, 0.02 + ruim, gemeten >= 0.8, bron)

        prijs = b["prijs_incl"]
        alles = None if prijs is None or kwh_a is None else prijs * kwh_a
        net = None if b["net"] is None or kwh_a is None else b["net"] * btw * kwh_a
        hef = None if b["heffing"] is None or kwh_a is None else b["heffing"] * btw * kwh_a
        energie = None if None in (alles, net, hef) else alles - net - hef
        rij("energie_eur", "Energie van je leverancier", energie, rel=0.04 + ruim, zeker=bruikbaar,
            sub="je contractformule zonder nettarief en heffingen" if energie is not None else "")
        st_net = rij("net_eur", "Nettarief per kWh", net, zeker=gemeten >= 0.8 or b["vast_tarief"]["net"], sub="tarieflijst van je netgebied" if net is not None else "")
        st_hef = rij("heffing_eur", "Heffingen", hef, zeker=gemeten >= 0.8 or b["vast_tarief"]["heffing"], sub="wettelijke accijns" if hef is not None else "")
        per_kwh = _plus(fact["energie_eur"], fact["net_eur"], fact["heffing_eur"])
        if per_kwh is not None:
            fact["samen"] = per_kwh
            rij("samen", "Alles per kWh samen", alles, rel=0.03 + ruim, zeker=bruikbaar, sub="energie + nettarief + heffingen")
        st_vast = rij("vaste_eur", "Vaste vergoeding", b["vaste_eur"])
        cap = b["cap"]
        st_cap = rij("cap_eur", "Capaciteitstarief", cap and cap["eur"], rel=0.03, zeker=bool(cap and cap["zeker"]),
                     sub=f"gemiddelde maandpiek {_nl(cap['kw'] * 1000, 0)} W" if cap else "")
        rij("data_eur", "Databeheer", b["data_eur"])
        inj = 0.0 if kwh_i is not None and kwh_i < 0.5 else None if kwh_i is None or b["inj_prijs"] is None else b["inj_prijs"] * kwh_i
        st_inj = rij("injectie_eur", "Vergoeding teruglevering", inj, rel=0.05 + ruim, zeker=bruikbaar)
        totaal = None if None in (alles, cap, inj) else alles + b["vaste_eur"] + b["data_eur"] + cap["eur"] - inj
        st_tot = rij("totaal_eur", "Totaal", totaal, vast=5.0, rel=0.03 + ruim, zeker=bruikbaar and bool(cap and cap["zeker"]))

        # ---- uitleg
        def zeg(soort, tekst):
            uitleg.append({"soort": soort, "tekst": tekst})

        if st_a == "anders":
            d = fact["afname_kwh"] - eigen_a
            zeg("let", f"Je factuur rekent {_nl(abs(d), 0)} kWh {'meer' if d > 0 else 'minder'} afname dan gemeten. "
                + ("Kijk of de periode en de meterstanden op je factuur juist zijn." if bron == "Fluvius" else
                   "Lees je Fluvius-kwartiertotalen in (hierboven): dan vergelijk je met de officiële meting."))
        if st_i == "anders":
            d = fact["injectie_kwh"] - eigen_i
            zeg("let", f"Je factuur rekent {_nl(abs(d), 0)} kWh {'meer' if d > 0 else 'minder'} teruglevering dan gemeten.")
        if st_net == "anders" and kwh_a:
            zeg("let", f"Het nettarief op je factuur is {_nl(fact['net_eur'] / btw / kwh_a * 100)} cent per kWh zonder btw, de tarieflijst zegt "
                       f"{_nl(b['net'] * 100)} cent. Kijk of je netgebied juist staat, en of databeheer of het capaciteitstarief niet in dit bedrag zit.")
        if st_hef == "anders" and kwh_a:
            zeg("let", f"De heffingen op je factuur zijn {_nl(fact['heffing_eur'] / btw / kwh_a * 100)} cent per kWh zonder btw, de wettelijke accijns is "
                       f"{_nl(b['heffing'] * 100)} cent. Bij een sociaal tarief is dat normaal.")
        if st_vast == "anders":
            zeg("let", f"De vaste vergoeding op je factuur komt neer op {_eur(fact['vaste_eur'] / b['dagen'] * 365)} per jaar; in Kwartiermeester staat "
                       f"{_eur(b['vaste_eur'] / b['dagen'] * 365)}. Aanpassen kan bij Instellingen → Prijzen.")
        if st_cap == "anders":
            zeg("let", f"Je factuur rekent met een gemiddelde maandpiek van ongeveer {_nl(fact['cap_eur'] / cap['eur'] * cap['kw'] * 1000, 0)} W, "
                       f"Kwartiermeester met {_nl(cap['kw'] * 1000, 0)} W. Vergelijk de maandpieken op je factuur met die bij Controle met Fluvius, "
                       "en kijk of het tarief bij Instellingen → Prijzen juist is.")
        if st_inj == "anders" and kwh_i:
            zeg("let", f"Je kreeg {_nl(fact['injectie_eur'] / kwh_i * 100)} cent per kWh teruglevering; met je instellingen zou dat "
                       f"{_nl(b['inj_prijs'] * 100)} cent zijn. Kijk de formule voor teruglevering na op je tariefkaart.")
        opslag = self._factuur_opslag(fact, b, kwh_a, inj, btw) if bruikbaar else None
        status = {r["sleutel"]: r["status"] for r in rijen}
        prijs_anders = "anders" in (status.get("samen") or status.get("energie_eur") or st_tot, )
        if opslag and prijs_anders and abs(opslag["factuur"] - opslag["ingesteld"]) >= 0.002:
            tekst = (f"Met een opslag van {_nl(opslag['factuur'], 4)} €/kWh zou de berekening uitkomen op je factuur. In Kwartiermeester staat "
                     f"{_nl(opslag['ingesteld'], 4)} €/kWh. ")
            if opslag["uit_totaal"]:
                tekst += "Dit is uit het totaal afgeleid: vul ook de andere regels in om te zien waar het verschil zit. "
            tekst += "Vergelijk met je tariefkaart. Klopt die met je factuur, pas dan je opslag aan bij Instellingen → Prijzen; klopt ze niet, vraag dan uitleg aan je leverancier."
            if opslag["nu"] is not None and abs(opslag["nu"] - opslag["factuur"]) >= 0.0005:
                tekst += (f" Het nettarief of de accijns is intussen veranderd: voor vandaag komt dat neer op {_nl(opslag['nu'], 4)} €/kWh.")
            zeg("let", tekst)
        delen = [fact[k] for k in ("energie_eur", "net_eur", "heffing_eur", "vaste_eur", "cap_eur")]
        if fact["totaal_eur"] is not None and None not in delen and (fact["injectie_eur"] is not None or not kwh_i):
            som = sum(delen) + (fact["data_eur"] or 0.0) - (fact["injectie_eur"] or 0.0)
            if abs(som - fact["totaal_eur"]) > 2:
                zeg("let", f"De regels die je invulde zijn samen {_eur(som)}, het totaal is {_eur(fact['totaal_eur'])}. Er ontbreekt een regel, of een bedrag is "
                           "met of zonder btw ingevuld. Gebruik het totaal van de stroom vóór aftrek van je voorschotten, zonder gas.")

        if b["gemeten"] < b["dagen"]:
            zeg("info", f"Voor {b['dagen'] - b['gemeten']} van de {b['dagen']} dagen zijn er geen metingen. "
                + ("Die dagen zijn bijgeteld aan het gemiddelde. " if gemeten >= 0.8 else "Dat is te weinig voor een oordeel over kWh en prijs. ")
                + "Lees je Fluvius-kwartiertotalen in (hierboven) om ze aan te vullen.")
        if b["gemeten"] and b["geprijsd"] < 0.98:
            zeg("info", "Nog niet alle EPEX-prijzen van deze periode zijn er.")
        if b["bronnen"]["dag"] > 0.1 * b["dagen"]:
            zeg("info", f"Van {b['bronnen']['dag']} dagen is alleen het dagtotaal gekend. Daarvoor is de gemiddelde dagprijs gebruikt.")
        if not self.settings.get("netgebied") and any(fact[k] is not None for k in ("energie_eur", "net_eur")):
            zeg("info", "Kies je netgebied bij Instellingen → Prijzen, dan worden energie en nettarief ook apart vergeleken.")
        elif b["net"] is None or b["heffing"] is None:
            zeg("info", "De nettarieven of heffingen van (een deel van) deze periode zitten niet in Kwartiermeester. Daarom is alleen de som per kWh te vergelijken.")
        if fact["cap_eur"] is not None or fact["totaal_eur"] is not None:
            if not cap:
                zeg("info", "Het capaciteitstarief is niet te berekenen: er ontbreken maandpieken, of je netgebied of tarief is niet ingevuld (Instellingen → Prijzen).")
            elif not cap["zeker"]:
                zeg("info", "Het capaciteitstarief is een schatting: niet alle maandpieken of tarieven van de voorbije 12 maanden zijn gekend.")
        if len(b["contracten"]) > 1:
            zeg("info", "In deze periode liepen meerdere contracten: " + ", ".join(c.get("naam") or "?" for c in b["contracten"]) + ". Elke dag is met het contract van toen berekend.")
        oordelen = [r["status"] for r in rijen]
        return {"rijen": rijen, "uitleg": uitleg, "opslag": opslag, "dagen": b["dagen"], "gemeten": b["gemeten"],
                "oordeel": "anders" if "anders" in oordelen else "ok" if "ok" in oordelen else "onbekend"}

    def _factuur_opslag(self, fact, b, kwh, inj, btw):
        """Welke opslag (€/kWh zonder btw) past bij deze factuur? Alleen met één contract in de periode."""
        if not kwh or kwh < 10 or b["epex_deel"] is None or len(b["contracten"]) != 1:
            return None
        per_kwh = lambda sleutel, lijst: fact[sleutel] / btw / kwh if fact[sleutel] is not None else lijst  # noqa: E731
        excl = None if fact["energie_eur"] is None else _plus(fact["energie_eur"] / btw / kwh, per_kwh("net_eur", b["net"]),
                                                              per_kwh("heffing_eur", b["heffing"]))
        uit_totaal = excl is None
        if uit_totaal:
            if fact["totaal_eur"] is None or not (b["cap"] and b["cap"]["zeker"]) or inj is None:
                return None
            of = lambda sleutel, eigen: fact[sleutel] if fact[sleutel] is not None else eigen  # noqa: E731
            excl = (fact["totaal_eur"] - of("vaste_eur", b["vaste_eur"]) - of("data_eur", b["data_eur"]) - of("cap_eur", b["cap"]["eur"])
                    + of("injectie_eur", inj)) / btw / kwh
        opslag = excl - b["epex_deel"]
        # Nettarief en accijns van toen vervangen door die van vandaag
        vandaag = datetime.now()
        nu = None
        oud = _plus(b["net"], b["heffing"])
        nieuw = _plus(tarieven.net_kwh(self.settings.get("netgebied"), vandaag.year), tarieven.heffing_kwh(vandaag.strftime("%Y-%m-%d")))
        if oud is not None and nieuw is not None:
            nu = round(opslag - oud + nieuw, 4)
        return {"factuur": round(opslag, 4), "ingesteld": round(b["opslag"], 4), "nu": nu, "uit_totaal": uit_totaal}
