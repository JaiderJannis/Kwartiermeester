"""Verwachte jaarkost naast je voorschot: wat kost je afrekeningsjaar, en betaal je genoeg of te veel per maand?

Voorbije dagen: zelfde gegevens en zelfde formule als de factuurcontrole (factuur.py). Komende dagen: dezelfde weekdag
een jaar eerder, bijgesteld met hoe je verbruik de laatste weken afwijkt van toen, aan de EPEX-prijzen van toen en je
contractformule van de dag zelf. Gas: gemeten m³, en voor de komende maanden de graaddagen van een normaal jaar.

Een mixin voor de Regelaar in capaciteit.py, net als factuur.py."""
import json
import math
import os
import threading
import time
from datetime import datetime, timedelta

import tarieven

FLUVIUS_MINIMUM_W = 2500
VERGELIJK_DAGEN = 42      # zoveel dagen vergelijken met een jaar eerder
VERVAL_DAGEN = 60         # dat verschil telt steeds minder mee voor dagen verder in de toekomst
BUURDAGEN = 21            # een dag zonder gegevens krijgt het gemiddelde van de dagen errond
# Marge op het deel dat nog moet komen. Stroom en piek: getoetst op drie jaar echte kwartieren (met nagebootste prijzen), op verschillende
# momenten in het jaar; ongeveer 4 van de 5 schattingen vallen erbinnen.
ONZEKER = {"stroom": 0.40, "gas": 0.15, "cap": 0.15}
# Graaddagen (16,5 °C) per maand in een normaal jaar: KMI-normalen 1991-2020 voor Ukkel, met de spreiding van dag tot dag
GRAADDAGEN = (396, 345, 291, 184, 94, 36, 15, 18, 62, 165, 279, 378)
MAX_VOORSCHOT = 5000


def _datum(tekst):
    try:
        return datetime.strptime(str(tekst or ""), "%Y-%m-%d")
    except ValueError:
        return None


def _plus_maanden(d, n):
    """Zelfde dag n maanden later (de 31ste wordt de laatste dag van een kortere maand)."""
    j, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    eerste = datetime(j, m + 1, 1)
    laatste = (eerste + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return eerste.replace(day=min(d.day, laatste.day))


def voorschotten_normaliseren(lijst):
    uit = {}
    for v in lijst if isinstance(lijst, list) else []:
        try:
            bedrag = float(v["bedrag"])
        except (TypeError, ValueError, KeyError):
            continue
        if not math.isfinite(bedrag) or not 0 <= bedrag <= MAX_VOORSCHOT:
            continue
        vanaf = _datum(v.get("vanaf"))
        uit[vanaf.strftime("%Y-%m-%d") if vanaf else ""] = round(bedrag, 2)
    return [{"vanaf": k, "bedrag": uit[k]} for k in sorted(uit)][-12:]


class JaarkostMixin:
    def _jaarkost_init(self):
        self._jk_cache = None
        self._jk_lock = threading.Lock()

    def _jk_periode(self, vandaag):
        """(begin, laatste dag, bron) van het lopende afrekeningsjaar."""
        start, bron = _datum(self.settings.get("afrekening_start")), "ingesteld"
        if not start:
            # Een ingevoerde jaarafrekening zegt wanneer het volgende jaar begint
            for f in reversed(self.facturen()):
                a, b = _datum(f.get("van")), _datum(f.get("tot"))
                if a and b and 330 <= (b - a).days <= 400:
                    start, bron = b + timedelta(days=1), "factuur"
                    break
        if not start:
            start, bron = datetime(vandaag.year, 1, 1), "kalenderjaar"
        n = vandaag.year - start.year
        begin = _plus_maanden(start, 12 * n)
        if begin > vandaag:
            n -= 1
            begin = _plus_maanden(start, 12 * n)
        return begin, _plus_maanden(start, 12 * (n + 1)) - timedelta(days=1), bron

    def _jk_voorschot(self, begin, vandaag):
        """Twaalf voorschotten in het afrekeningsjaar, elk aan het bedrag dat toen gold."""
        lijst = self.settings.get("voorschotten") or []
        if not lijst:
            return None
        betaald = totaal = 0.0
        rest = 0
        for k in range(12):
            d = _plus_maanden(begin, k)
            dag = d.strftime("%Y-%m-%d")
            bedrag = next((v["bedrag"] for v in reversed(lijst) if v["vanaf"] <= dag), lijst[0]["bedrag"])
            totaal += bedrag
            if d <= vandaag:
                betaald += bedrag
            else:
                rest += 1
        dag = vandaag.strftime("%Y-%m-%d")
        nu = next((v["bedrag"] for v in reversed(lijst) if v["vanaf"] <= dag), lijst[0]["bedrag"])
        return {"nu": nu, "jaar": totaal, "betaald": betaald, "resterend": rest}

    # ------------------------------------------------------------- stroom
    def _jk_stroom(self, begin, eind, vandaag):
        van = begin - timedelta(days=728 + BUURDAGEN)
        gisteren = vandaag - timedelta(days=1)
        fluvius = self._factuur_fluvius(van.timestamp(), vandaag.timestamp())
        ruw = {d: rij for d, bron, rij in self._factuur_dagen(van, gisteren, fluvius) if bron}
        epex, nodig, sommen = self._factuur_epex(), set(), {}

        def som(d):
            """(afname, Σ afname × EPEX, injectie, Σ injectie × EPEX) van een gemeten dag; None zonder gegevens of prijs."""
            if d not in sommen:
                sommen[d] = None
                if d in ruw:
                    a = ax = i = ix = 0.0
                    n = 0
                    for q, qa, qi, e in ruw[d]:
                        e = epex.get(q) if e is None else e
                        if e is None:
                            continue
                        n, a, ax, i, ix = n + 1, a + qa, ax + qa * e, i + qi, ix + qi * e
                    if n < 0.95 * len(ruw[d]):
                        nodig.add(d.strftime("%Y-%m"))
                    else:
                        deel = len(ruw[d]) / n
                        sommen[d] = (a * deel, ax * deel, i * deel, ix * deel)
            return sommen[d]

        def referentie(d):
            """Dezelfde weekdag een jaar eerder, anders twee jaar eerder, anders het gemiddelde van de dagen errond."""
            for terug in (364, 728):
                if som(d - timedelta(days=terug)):
                    return som(d - timedelta(days=terug))
            for terug in (364, 728):
                buren = [x for x in (som(d - timedelta(days=terug + k)) for k in range(-BUURDAGEN, BUURDAGEN + 1)) if x]
                if len(buren) >= 7:
                    return tuple(sum(x[k] for x in buren) / len(buren) for k in range(4))
            return None

        def verhouding(k):
            """Verbruik (1) of injectie (2) van de laatste weken tegenover dezelfde dagen een jaar eerder."""
            nu_, toen, n = 0.0, 0.0, 0
            for x in range(1, VERGELIJK_DAGEN + 1):
                d = vandaag - timedelta(days=x)
                r = d - timedelta(days=364)
                if d in ruw and r in ruw:
                    nu_, toen, n = nu_ + sum(q[k] for q in ruw[d]), toen + sum(q[k] for q in ruw[r]), n + 1
            return min(max(nu_ / toen, 0.6), 1.6) if n >= 14 and toen > 20 else 1.0
        fa, fi = verhouding(1), verhouding(2)

        uit = {x: {"afname_kwh": 0.0, "injectie_kwh": 0.0, "afname_eur": 0.0, "injectie_eur": 0.0, "vast_eur": 0.0}
               for x in ("nu", "straks")}
        ontbreekt = geschat = 0
        d = begin
        while d <= eind:
            c = self.actief_contract((d + timedelta(hours=12)).timestamp()) or self.settings
            doel = uit["nu" if d < vandaag else "straks"]
            doel["vast_eur"] += (c.get("vaste_kost") or 0.0) / 365 + tarieven.databeheer(d.year) / 365
            s, ga, gi = som(d) if d < vandaag else None, 1.0, 1.0
            if s is None:
                s = referentie(d)
                geschat += d < vandaag
                gewicht = math.exp(-max((d - vandaag).days, 0) / VERVAL_DAGEN)
                ga, gi = 1 + (fa - 1) * gewicht, 1 + (fi - 1) * gewicht
            if s is None:
                ontbreekt += 1
            else:
                a, ax, i, ix = s[0] * ga, s[1] * ga, s[2] * gi, s[3] * gi
                doel["afname_kwh"] += a
                doel["injectie_kwh"] += i
                doel["afname_eur"] += (ax * c["prijs_vermenigvuldiger"] + a * c["prijs_opslag"]) * (1 + c["prijs_btw"] / 100)
                doel["injectie_eur"] += (ix * c["inj_factor"] - i * c["inj_kost"]) if c.get("inj_actief") else i * (c.get("inj_vast") or 0.0)
            d += timedelta(days=1)
        return {**uit, "ontbreekt": ontbreekt, "geschat": geschat, "nodig": nodig, "factor": fa, "fluvius": fluvius}

    def _jk_cap(self, begin, eind, vandaag, fluvius):
        """Capaciteitstarief over het jaar: (tot nu, straks) in €. Komende maanden krijgen je gemiddelde maandpiek."""
        sinds = _plus_maanden(begin.replace(day=1), -12)
        per_kwartier = {r["ts"]: r["gem_w"] for r in self.db.kwartieren(sinds.timestamp()) if r["gem_w"] is not None}
        per_kwartier.update({q: v[0] * 4000 for q, v in fluvius.items() if q >= sinds.timestamp()})
        pieken = {}
        for q, w in per_kwartier.items():
            m = datetime.fromtimestamp(q).strftime("%Y-%m")
            pieken[m] = max(pieken.get(m, FLUVIUS_MINIMUM_W), w)
        deze = vandaag.strftime("%Y-%m")
        vol = [pieken[m] for m in sorted(pieken) if m < deze][-12:] or list(pieken.values())
        if not vol:
            return None
        gem = sum(vol) / len(vol)
        # Een maand die nog loopt, kan nog een hogere piek krijgen
        pieken[deze] = max(pieken.get(deze, 0), gem) if vandaag.day < 20 or deze not in pieken else pieken[deze]
        m = _plus_maanden(vandaag.replace(day=1), 1)
        while m <= eind:
            pieken[m.strftime("%Y-%m")] = gem
            m = _plus_maanden(m, 1)
        nu_eur = straks_eur = 0.0
        m = begin.replace(day=1)
        while m <= eind:
            tarief = self.cap_tarief_voor(m.year)
            if not tarief:
                return None
            venster = [pieken[x] for x in (_plus_maanden(m, -k).strftime("%Y-%m") for k in range(12)) if x in pieken]
            per_dag = sum(venster) / len(venster) / 1000 * tarief / 12 / (_plus_maanden(m, 1) - m).days if venster else 0.0
            d = max(m, begin)
            while d < _plus_maanden(m, 1) and d <= eind:
                if d < vandaag:
                    nu_eur += per_dag
                else:
                    straks_eur += per_dag
                d += timedelta(days=1)
            m = _plus_maanden(m, 1)
        return {"nu": nu_eur, "straks": straks_eur, "gem_w": round(gem)}

    # ------------------------------------------------------------- gas
    def _jk_gas(self, begin, eind, vandaag):
        rijen = {r["dag"]: r for r in self.db.kosten_dagen((begin - timedelta(days=366)).strftime("%Y-%m-%d"))}
        eerste = min((x for x, r in rijen.items() if (r.get("gas_m3") or 0) > 0), default=None)
        fit = self.gas_overzicht().get("fit") if eerste else None
        if not fit or fit["per_graaddag_m3"] <= 0:
            return None
        uit = {"nu": 0.0, "straks": 0.0, "m3": 0.0}
        d = begin
        while d <= eind:
            dag = d.strftime("%Y-%m-%d")
            r = rijen.get(dag) or {}
            if eerste <= dag and d < vandaag and r.get("gas_m3") is not None:
                m3 = r["gas_m3"]
            else:
                if r.get("temp_gem") is not None and d < vandaag:
                    graden = max(16.5 - r["temp_gem"], 0)
                else:
                    maand = d.replace(day=1)
                    graden = GRAADDAGEN[d.month - 1] / (_plus_maanden(maand, 1) - maand).days
                m3 = fit["basis_m3"] + fit["per_graaddag_m3"] * graden
            c = self.actief_contract((d + timedelta(hours=12)).timestamp()) or self.settings
            uit["nu" if d < vandaag else "straks"] += m3 * (c.get("gas_prijs") or 0.0)
            uit["m3"] += m3
            d += timedelta(days=1)
        return uit

    # ------------------------------------------------------------- overzicht
    def jaarkost(self):
        try:
            stempel = os.path.getmtime(self._factuur_pad("fluvius.json"))
        except OSError:
            stempel = 0
        nu = time.time()
        vandaag = datetime.fromtimestamp(nu).replace(hour=0, minute=0, second=0, microsecond=0)
        s = self.settings
        sleutel = json.dumps([stempel, str(vandaag), [s.get(k) for k in (
            "voorschotten", "afrekening_start", "voorschot_gas", "contracten", "netgebied", "cap_tarief")],
            [f.get("tot") for f in self.facturen()]], sort_keys=True)
        with self._jk_lock:
            c = self._jk_cache
            if c and c[0] == sleutel and nu - c[1] < 3600:
                return c[2]
            uit = self._jaarkost(vandaag, nu)
            self._jk_cache = None if uit.get("bezig") or uit.get("prijsfout") else (sleutel, nu, uit)
            return uit

    def _jk_prijzen_ophalen(self, nodig, nu):
        """Ontbrekende EPEX-maanden ophalen, samen met de factuurcontrole. Geeft terug of er nu iets loopt."""
        ophalen = sorted(m for m in nodig if nu - self._fact_epex_geprobeerd.get(m, 0) > 900)
        with self._fact_epex_lock:
            start = bool(ophalen) and not self._fact_epex_bezig
            if start:
                self._fact_epex_bezig = True
        if start:
            threading.Thread(target=self._factuur_epex_ophalen, args=(ophalen,), daemon=True).start()
        return bool(nodig) and self._fact_epex_bezig

    def _jaarkost(self, vandaag, nu):
        begin, eind, bron = self._jk_periode(vandaag)
        voorschot = self._jk_voorschot(begin, vandaag)
        uit = {"van": begin.strftime("%Y-%m-%d"), "tot": eind.strftime("%Y-%m-%d"), "periode_bron": bron,
               "voorschot": voorschot, "met_gas": bool(self.settings.get("voorschot_gas")), "genoeg": False}
        st = self._jk_stroom(begin, eind, vandaag)
        if st["nodig"]:
            uit["bezig"] = self._jk_prijzen_ophalen(st["nodig"], nu)
            if uit["bezig"]:
                return uit
            uit["prijsfout"] = True
        if st["ontbreekt"]:
            return {**uit, "ontbreekt": st["ontbreekt"]}
        cap = self._jk_cap(begin, eind, vandaag, st["fluvius"])
        gas = self._jk_gas(begin, eind, vandaag) if uit["met_gas"] else None
        a, b = st["nu"], st["straks"]
        rijen = [("Stroom van het net", a["afname_eur"], b["afname_eur"]),
                 ("Vergoeding teruglevering", -a["injectie_eur"], -b["injectie_eur"])]
        if cap:
            rijen.append(("Capaciteitstarief", cap["nu"], cap["straks"]))
        rijen.append(("Vaste vergoeding en databeheer", a["vast_eur"], b["vast_eur"]))
        if gas:
            rijen.append(("Gas", gas["nu"], gas["straks"]))
        tot_nu, straks = sum(r[1] for r in rijen), sum(r[2] for r in rijen)
        kost = tot_nu + straks
        marge = (ONZEKER["stroom"] * (b["afname_eur"] + abs(b["injectie_eur"])) + ONZEKER["cap"] * (cap["straks"] if cap else 0.0)
                 + ONZEKER["gas"] * (gas["straks"] if gas else 0.0))
        uit.update({"genoeg": True, "kost": round(kost), "tot_nu": round(tot_nu), "marge": round(marge),
                    "rijen": [{"naam": n, "nu": round(x, 2), "straks": round(y, 2)} for n, x, y in rijen],
                    "dagen_voorbij": (vandaag - begin).days, "dagen": (eind - begin).days + 1, "geschat": st["geschat"],
                    "afname_kwh": round(a["afname_kwh"] + b["afname_kwh"]), "injectie_kwh": round(a["injectie_kwh"] + b["injectie_kwh"]),
                    "factor": round(st["factor"], 2), "gem_piek_w": cap["gem_w"] if cap else None, "zonder_cap": cap is None,
                    "zonder_gas": uit["met_gas"] and gas is None, "gas_m3": round(gas["m3"]) if gas else None,
                    "per_maand": max(math.ceil(kost / 12), 0)})
        if voorschot and not uit["zonder_gas"]:
            saldo = kost - voorschot["jaar"]   # positief: bijbetalen
            speling = max(marge / 2, 0.05 * abs(kost), 25)
            uit.update({"saldo": round(saldo), "oordeel": "juist" if abs(saldo) <= speling else "te_laag" if saldo > 0 else "te_hoog",
                        "op_nul": max(math.ceil((kost - voorschot["betaald"]) / voorschot["resterend"]), 0)
                        if voorschot["resterend"] >= 3 else None})
        return uit
