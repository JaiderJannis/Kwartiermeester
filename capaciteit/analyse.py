"""Analyse en extra's voor Kwartiermeester: kwartierdetails, leveranciers vergelijken, controle met Fluvius,
batterijgezondheid, wat-als-simulatie, prijzen van morgen, vakantiemodus en melding bij een nieuwe versie.

Alles hier is een mixin voor de Regelaar in capaciteit.py: het gebruikt self.settings, self.db, self.ha, ..."""
import csv
import io
import json
import logging
import math
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import quote

log = logging.getLogger("capaciteit")

KWARTIER = 900
FLUVIUS_MINIMUM_W = 2500
VERSIE = "0"          # wordt door capaciteit.py ingevuld
PRIJS_URL = ""
UPDATE_URL = os.environ.get("CAP_UPDATE_URL",
                            "https://raw.githubusercontent.com/JaiderJannis/kwartiermeester/main/capaciteit/")

# Energiedeel van de leverancier (excl. btw): prijs = EPEX × factor + opslag (€/kWh).
# Netkosten, heffingen en capaciteitstarief zijn bij elke leverancier gelijk en tellen dus niet mee.
LEVERANCIERS_STANDAARD = [
    {"id": "engie", "naam": "ENGIE Dynamic", "factor": 1.039, "opslag": 0.009, "vast": 100.70,
     "inj_factor": 1.0, "inj_kost": 0.013, "huidig": True,
     "bron": "jouw factuur; opslag is een schatting – kijk op je tariefkaart"},
    {"id": "total", "naam": "TotalEnergies myDynamic", "factor": 1.035, "opslag": 0.0165, "vast": 90.0,
     "inj_factor": 1.0, "inj_kost": 0.013, "huidig": False, "bron": "tariefkaart juni 2026"},
    {"id": "eneco", "naam": "Eneco Zon & Wind Dynamisch", "factor": 1.02, "opslag": 0.010, "vast": 100.0,
     "inj_factor": 1.0, "inj_kost": 0.01188, "huidig": False, "bron": "tariefkaart augustus 2026"},
    {"id": "ecopower", "naam": "Ecopower Dynamische burgerstroom", "factor": 1.02, "opslag": 0.004, "vast": 60.0,
     "inj_factor": 0.98, "inj_kost": 0.015, "huidig": False, "bron": "tariefkaart januari 2026 (enkel voor coöperanten)"},
]


def _iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat()


def _tijd(tekst):
    return datetime.fromisoformat(str(tekst).replace("Z", "+00:00")).timestamp()


def _versie(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:3])


def _komma(x, n=2):
    return f"{x:.{n}f}".replace(".", ",")


def _getal(tekst):
    t = str(tekst or "").strip().replace("\xa0", "").replace(" ", "")
    if not t:
        return None
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".")
    else:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _datum_tijd(datum, tijd):
    datum = str(datum or "").strip()
    tijd = (str(tijd or "").strip() or "00:00:00")[:8]
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            d = datetime.strptime(datum, fmt)
            break
        except ValueError:
            continue
    else:
        return None
    try:
        delen = [int(x) for x in tijd.split(":")]
    except ValueError:
        return None
    return d.replace(hour=delen[0], minute=delen[1] if len(delen) > 1 else 0).timestamp()


class AnalyseMixin:
    # ------------------------------------------------------------- opslag
    def _analyse_init(self):
        self.update_beschikbaar = None
        self._update_gemeld = None
        self._morgen_gemeld = None
        self._det = None

    def _analyse_state(self):
        return {"update_gemeld": self._update_gemeld, "morgen_gemeld": self._morgen_gemeld}

    def _analyse_herstel(self, st):
        st = st or {}
        self._update_gemeld = st.get("update_gemeld")
        self._morgen_gemeld = st.get("morgen_gemeld")

    def _data_map(self):
        return os.path.dirname(os.path.abspath(self.settings_bestand.pad))

    # ------------------------------------------------------------- kwartierdetails
    def _detail_bijwerken(self, nu):
        """Houdt per kwartier bij hoeveel kWh er van/naar het net, de zon en de batterij ging, met de EPEX-prijs.
        Met energietellers wordt het verschil van de tellers gebruikt, anders het vermogen × tijd."""
        q = (int(nu) // KWARTIER) * KWARTIER
        d = self._det
        if d is None or d["q"] != q:
            stand = {}
            if self.tellers_actief():
                try:
                    stand = self._tellers_lezen()
                except Exception:  # noqa: BLE001
                    stand = {}
            if d is not None and q - d["q"] == KWARTIER:
                try:
                    self._detail_afsluiten(d, stand)
                except Exception as e:  # noqa: BLE001
                    log.info("Kwartierdetail bewaren: %s", e)
            self._det = {"q": q, "t": nu, "a": 0.0, "i": 0.0, "bl": 0.0, "bo": 0.0, "z": 0.0,
                         "soc0": self.soc, "tellers": stand}
            return
        dt = min(max(nu - d["t"], 0.0), 60.0)
        d["t"] = nu
        if not self.verbonden():
            return
        net = self.net_w or 0.0
        batt = self.batt_w or 0.0
        d["a"] += max(net, 0.0) * dt / 3.6e6
        d["i"] += max(-net, 0.0) * dt / 3.6e6
        d["bl"] += max(batt, 0.0) * dt / 3.6e6
        d["bo"] += max(-batt, 0.0) * dt / 3.6e6
        d["z"] += max(self.pv_w or 0.0, 0.0) * dt / 3.6e6

    def _detail_afsluiten(self, d, stand):
        rij = {k: round(d[k], 4) for k in ("a", "i", "bl", "bo", "z")}
        if self.batt_w is None and not self.ent.get("entiteit_batterij"):
            rij.pop("bl"), rij.pop("bo")
        if self.pv_w is None and not self.settings.get("entiteit_pv"):
            rij.pop("z")
        oud = d.get("tellers") or {}
        for naam, sleutel in (("afname", "a"), ("injectie", "i"), ("zon", "z"), ("batt_laad", "bl"), ("batt_ontlaad", "bo")):
            if naam in oud and naam in stand:
                delta = stand[naam] - oud[naam]
                if 0 <= delta < 30:
                    rij[sleutel] = round(delta, 4)
        e = self.prijzen.epex_op(d["q"])
        if e is not None:
            rij["e"] = round(e, 5)
        if d.get("soc0") is not None:
            rij["s0"] = round(d["soc0"], 1)
        if self.soc is not None:
            rij["s1"] = round(self.soc, 1)
        self.db.detail_opslaan(d["q"], rij)

    def detail_historiek(self, dagen=10):
        """Eenmalig: kwartierdetails van de afgelopen dagen uit de tellergeschiedenis van Home Assistant."""
        s = self.settings
        tellers = self.tellers_actief()
        if not tellers.get("afname") or s.get("detail_historiek_gedaan"):
            return
        nu = time.time()
        begin = (int(nu - dagen * 86400) // KWARTIER) * KWARTIER
        eind = (int(nu) // KWARTIER) * KWARTIER
        reeksen = {}
        for naam, ent in tellers.items():
            pad = (f"/api/history/period/{quote(_iso(begin - 3600))}?filter_entity_id={ent}"
                   f"&end_time={quote(_iso(eind))}&no_attributes&minimal_response")
            try:
                data = self.ha._req("GET", pad) or []
                eenheid = str((self.ha.toestand(ent).get("attributes") or {}).get("unit_of_measurement") or "")
            except Exception as e:  # noqa: BLE001
                log.info("Geschiedenis van %s niet opgehaald: %s", ent, e)
                continue
            factor = 0.001 if eenheid == "Wh" else 1000.0 if eenheid == "MWh" else 1.0
            punten = []
            for st in (data[0] if data else []):
                try:
                    punten.append((_tijd(st.get("last_changed") or st.get("last_updated")), float(st["state"]) * factor))
                except (KeyError, ValueError, TypeError):
                    continue
            punten.sort()
            if punten:
                reeksen[naam] = punten
        if "afname" not in reeksen:
            return
        grenzen = list(range(begin, eind + 1, KWARTIER))

        def op_grenzen(punten):
            uit, j, laatst = [], 0, None
            for g in grenzen:
                while j < len(punten) and punten[j][0] <= g:
                    laatst = punten[j][1]
                    j += 1
                uit.append(laatst)
            return uit

        waarden = {naam: op_grenzen(p) for naam, p in reeksen.items()}
        try:
            epex = self.epex_historisch(begin, eind)
        except Exception as e:  # noqa: BLE001
            log.info("Oude kwartierprijzen niet opgehaald: %s", e)
            epex = {}
        sleutels = {"afname": "a", "injectie": "i", "zon": "z", "batt_laad": "bl", "batt_ontlaad": "bo"}
        rijen = []
        for n, q in enumerate(grenzen[:-1]):
            rij = {}
            for naam, w in waarden.items():
                if w[n] is None or w[n + 1] is None:
                    continue
                delta = w[n + 1] - w[n]
                if 0 <= delta < 30:
                    rij[sleutels[naam]] = round(delta, 4)
            if "a" not in rij:
                continue
            if q in epex:
                rij["e"] = round(epex[q], 5)
            rijen.append((q, rij))
        self.db.details_aanvullen(rijen)
        s["detail_historiek_gedaan"] = True
        self.settings_bestand.bewaren(s)
        self.gebeurtenis(f"Kwartierdetails aangevuld uit je meters: {len(rijen) / 96:.0f} dagen".replace(".", ","))

    def epex_historisch(self, van, tot):
        data = self.prijzen._download(PRIJS_URL.format(start=datetime.fromtimestamp(van).date().isoformat(),
                                                       einde=(datetime.fromtimestamp(tot).date() + timedelta(days=1)).isoformat()))
        tijden, prijzen = data["unix_seconds"], data["price"]
        uit = {}
        for i, (t, p) in enumerate(zip(tijden, prijzen)):
            if p is None:
                continue
            duur = (tijden[i + 1] - t) if i + 1 < len(tijden) else KWARTIER
            for q in range(int(t), int(t + min(duur, 3600)), KWARTIER):
                uit[(q // KWARTIER) * KWARTIER] = p / 1000.0
        return uit

    def _details(self, dagen):
        rijen = self.db.details(time.time() - dagen * 86400)
        return [r for r in rijen if "a" in r]

    # ------------------------------------------------------------- leveranciers vergelijken
    @staticmethod
    def _leveranciers_normaliseren(lijst):
        uit = []
        for i, l in enumerate(lijst if isinstance(lijst, list) else []):
            if not isinstance(l, dict):
                continue
            def getal(k, std, lo, hi):
                try:
                    return round(min(max(float(l.get(k, std)), lo), hi), 5)
                except (TypeError, ValueError):
                    return std
            naam = str(l.get("naam") or "").strip()[:60]
            if not naam:
                continue
            uit.append({"id": re.sub(r"[^\w-]", "", str(l.get("id") or f"lev{i}"))[:30] or f"lev{i}", "naam": naam,
                        "factor": getal("factor", 1.0, 0.5, 2.0), "opslag": getal("opslag", 0.01, -0.2, 0.5),
                        "vast": getal("vast", 0.0, 0.0, 1000.0), "inj_factor": getal("inj_factor", 1.0, 0.0, 2.0),
                        "inj_kost": getal("inj_kost", 0.0, -0.2, 0.5), "huidig": bool(l.get("huidig")),
                        "bron": str(l.get("bron") or "")[:120]})
        if uit and sum(1 for l in uit if l["huidig"]) > 1:
            eerste = next(l for l in uit if l["huidig"])
            for l in uit:
                l["huidig"] = l is eerste
        return uit[:12]

    def leveranciers_vergelijken(self, dagen=30):
        s = self.settings
        rijen = [r for r in self._details(dagen) if r.get("e") is not None]
        if len(rijen) < 96:
            return {"fout": "Nog te weinig kwartiergegevens. Kwartiermeester houdt ze bij sinds versie 5.4.0 "
                            "(met energietellers ook de 10 dagen ervoor). Kom over een dag terug.",
                    "kwartieren": len(rijen)}
        n_dagen = len(rijen) / 96
        btw = 1 + s.get("prijs_btw", 6) / 100
        afname = sum(r["a"] for r in rijen)
        injectie = sum(r.get("i", 0.0) for r in rijen)
        gewogen = sum(r["a"] * r["e"] for r in rijen) / afname if afname > 0.01 else None
        gem = sum(r["e"] for r in rijen) / len(rijen)
        uit = []
        for l in s.get("leveranciers") or []:
            kost = sum(r["a"] * (r["e"] * l["factor"] + l["opslag"]) for r in rijen) * btw
            opbrengst = sum(r.get("i", 0.0) * (r["e"] * l["inj_factor"] - l["inj_kost"]) for r in rijen)
            vast = l["vast"] * n_dagen / 365
            totaal = kost - opbrengst + vast
            uit.append({"id": l["id"], "naam": l["naam"], "huidig": l["huidig"], "bron": l["bron"],
                        "afname_eur": round(kost, 2), "injectie_eur": round(opbrengst, 2), "vast_eur": round(vast, 2),
                        "totaal_eur": round(totaal, 2), "per_jaar_eur": round(totaal * 365 / n_dagen)})
        uit.sort(key=lambda x: x["totaal_eur"])
        huidig = next((x for x in uit if x["huidig"]), None)
        for x in uit:
            x["verschil_jaar_eur"] = round(x["per_jaar_eur"] - huidig["per_jaar_eur"]) if huidig else None
        return {"dagen": round(n_dagen, 1), "afname_kwh": round(afname, 1), "injectie_kwh": round(injectie, 1),
                "epex_gewogen": None if gewogen is None else round(gewogen, 4), "epex_gemiddeld": round(gem, 4),
                "leveranciers": uit}

    # ------------------------------------------------------------- controle met Fluvius
    def fluvius_inlezen(self, tekst):
        """Leest de kwartiertotalen uit 'Mijn Fluvius' (Verbruikshistoriek → kwartiertotalen, CSV)."""
        tekst = tekst.lstrip("﻿")
        eerste = tekst.splitlines()[0] if tekst else ""
        scheiding = ";" if eerste.count(";") >= eerste.count(",") else ","
        lezer = csv.reader(io.StringIO(tekst), delimiter=scheiding)
        kop = [k.strip().lower() for k in next(lezer, [])]

        def kolom(*woorden, niet=()):
            for i, k in enumerate(kop):
                if all(w in k for w in woorden) and not any(n in k for n in niet):
                    return i
            return None
        k_vd, k_vt = kolom("van", "datum"), kolom("van", "tijd")
        k_td, k_tt = kolom("tot", "datum"), kolom("tot", "tijd")
        k_reg, k_vol = kolom("register"), kolom("volume")
        if k_vd is None or k_vol is None:
            raise ValueError("Dit lijkt geen Fluvius-bestand. Kies in Mijn Fluvius bij Verbruikshistoriek "
                             "'Kwartiertotalen' en download als CSV.")
        afname, injectie = {}, {}
        lang = 0
        for rij in lezer:
            if len(rij) <= max(k_vd, k_vol):
                continue
            t0 = _datum_tijd(rij[k_vd], rij[k_vt] if k_vt is not None else "")
            vol = _getal(rij[k_vol])
            if t0 is None or vol is None:
                continue
            if k_td is not None and k_tt is not None:
                t1 = _datum_tijd(rij[k_td], rij[k_tt])
                if t1 is not None and t1 - t0 > KWARTIER * 1.5:
                    lang += 1
                    continue
            q = (int(t0) // KWARTIER) * KWARTIER
            reg = rij[k_reg].lower() if k_reg is not None and len(rij) > k_reg else "afname"
            doel = injectie if "injectie" in reg else afname
            doel[q] = doel.get(q, 0.0) + vol
        if not afname:
            if lang:
                raise ValueError("Dit bestand bevat dag- of maandtotalen. Kies in Mijn Fluvius 'Kwartiertotalen'.")
            raise ValueError("Geen kwartierwaarden gevonden in dit bestand.")
        pad = os.path.join(self._data_map(), "fluvius.json")
        bestaand = {}
        try:
            with open(pad, encoding="utf-8") as f:
                bestaand = json.load(f)
        except (OSError, ValueError):
            pass
        a = {**(bestaand.get("afname") or {}), **{str(k): round(v, 4) for k, v in afname.items()}}
        i = {**(bestaand.get("injectie") or {}), **{str(k): round(v, 4) for k, v in injectie.items()}}
        with open(pad + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"afname": a, "injectie": i}, f)
        os.replace(pad + ".tmp", pad)
        self.gebeurtenis(f"Fluvius-gegevens ingelezen: {len(afname)} kwartieren")
        return self.fluvius_vergelijken()

    def fluvius_vergelijken(self):
        pad = os.path.join(self._data_map(), "fluvius.json")
        try:
            with open(pad, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {"leeg": True}
        afname = {int(k): v for k, v in (data.get("afname") or {}).items()}
        if not afname:
            return {"leeg": True}
        van, tot = min(afname), max(afname)
        eigen = {r["ts"]: r["a"] * 4000 for r in self.db.details(van, tot + 1)}  # ook aangevuld uit de tellers
        eigen.update({r["ts"]: r["gem_w"] for r in self.db.kwartieren(van) if r["ts"] <= tot})
        maanden = {}
        for q, kwh in afname.items():
            m = datetime.fromtimestamp(q).strftime("%Y-%m")
            x = maanden.setdefault(m, {"maand": m, "fl_piek_w": 0, "fl_ts": None, "km_piek_w": 0, "km_ts": None,
                                       "fl_kwh": 0.0, "km_kwh": 0.0, "kwartieren": 0, "km_bij_fl_piek_w": None})
            w = kwh * 4000
            x["fl_kwh"] += kwh
            if w > x["fl_piek_w"]:
                x["fl_piek_w"], x["fl_ts"] = w, q
            if q in eigen:
                x["kwartieren"] += 1
                x["km_kwh"] += eigen[q] / 4000
                if eigen[q] > x["km_piek_w"]:
                    x["km_piek_w"], x["km_ts"] = eigen[q], q
        afwijkingen = [abs(eigen[q] - afname[q] * 4000) for q in afname if q in eigen]
        for x in maanden.values():
            x["km_bij_fl_piek_w"] = eigen.get(x["fl_ts"])
            x["fl_piek_w"], x["km_piek_w"] = round(x["fl_piek_w"]), round(x["km_piek_w"])
            x["fl_kwh"], x["km_kwh"] = round(x["fl_kwh"], 1), round(x["km_kwh"], 1)
            tarief = self.settings.get("cap_tarief") or 0.0
            x["verschil_eur_maand"] = round((max(x["fl_piek_w"], FLUVIUS_MINIMUM_W) - max(x["km_piek_w"], FLUVIUS_MINIMUM_W))
                                           / 1000 * tarief / 12, 2) if x["kwartieren"] else None
        return {"van": van, "tot": tot, "kwartieren": len(afname), "gemeten": len(afwijkingen),
                "gem_afwijking_w": round(sum(afwijkingen) / len(afwijkingen)) if afwijkingen else None,
                "groot_afwijkend": sum(1 for a in afwijkingen if a > 500),
                "maanden": [maanden[m] for m in sorted(maanden)]}

    # ------------------------------------------------------------- batterijgezondheid
    def batterij_gezondheid(self):
        s = self.settings
        cap = s.get("batterij_capaciteit_kwh") or 0.0
        nu = time.time()
        dagen = self.db.kosten_dagen((datetime.fromtimestamp(nu) - timedelta(days=400)).strftime("%Y-%m-%d"))
        dagen = [d for d in dagen if d.get("batt_laad_kwh") is not None and d.get("batt_ontlaad_kwh") is not None]
        if not dagen:
            return {"leeg": True, "uitleg": "Koppel bij Instellingen → Meters de tellers 'Batterij geladen' en "
                                            "'Batterij ontladen' (totaal kWh), dan volgt Kwartiermeester je batterij op."}
        maanden = {}
        for d in dagen:
            m = maanden.setdefault(d["dag"][:7], {"maand": d["dag"][:7], "laad": 0.0, "ontlaad": 0.0, "dagen": 0})
            m["laad"] += d["batt_laad_kwh"]
            m["ontlaad"] += d["batt_ontlaad_kwh"]
            m["dagen"] += 1
        lijst = []
        for m in sorted(maanden):
            x = maanden[m]
            lijst.append({"maand": m, "dagen": x["dagen"], "geladen_kwh": round(x["laad"], 1), "ontladen_kwh": round(x["ontlaad"], 1),
                          "rendement": round(x["ontlaad"] / x["laad"] * 100, 1) if x["laad"] > 5 else None,
                          "cycli": round(x["ontlaad"] / cap, 1) if cap else None})
        recent = [d for d in dagen if d["dag"] >= (datetime.fromtimestamp(nu) - timedelta(days=30)).strftime("%Y-%m-%d")]
        laad = sum(d["batt_laad_kwh"] for d in recent)
        ontlaad = sum(d["batt_ontlaad_kwh"] for d in recent)
        rendement = ontlaad / laad if laad > 5 and len(recent) >= 7 else None
        totaal_ontladen = sum(d["batt_ontlaad_kwh"] for d in dagen)
        # Werkelijke capaciteit: kWh die er in ging per % dat de batterij steeg (alleen kwartieren met enkel laden)
        geschat = None
        try:
            kw = self.db.details(nu - 60 * 86400)
            erin, stijging, eruit, daling = 0.0, 0.0, 0.0, 0.0
            for r in kw:
                if r.get("s0") is None or r.get("s1") is None or "bl" not in r or "bo" not in r:
                    continue
                ds = r["s1"] - r["s0"]
                if r["bl"] > 0.05 and r["bo"] < 0.005 and ds > 0:
                    erin += r["bl"]
                    stijging += ds
                elif r["bo"] > 0.05 and r["bl"] < 0.005 and ds < 0:
                    eruit += r["bo"]
                    daling += -ds
            schattingen = []
            eta = math.sqrt(rendement) if rendement else 0.95
            if stijging >= 40:
                schattingen.append(erin * eta / (stijging / 100))
            if daling >= 40:
                schattingen.append(eruit / eta / (daling / 100))
            if schattingen:
                geschat = sum(schattingen) / len(schattingen)
        except Exception as e:  # noqa: BLE001
            log.info("Capaciteit schatten: %s", e)
        return {"rendement": None if rendement is None else round(rendement * 100, 1),
                "geladen_30d": round(laad, 1), "ontladen_30d": round(ontlaad, 1),
                "cycli_30d": round(ontlaad / cap, 1) if cap else None,
                "cycli_totaal": round(totaal_ontladen / cap) if cap else None,
                "sinds": dagen[0]["dag"], "capaciteit_kwh": cap,
                "capaciteit_geschat_kwh": None if geschat is None else round(geschat, 1),
                "maanden": lijst[-12:]}

    # ------------------------------------------------------------- wat als
    def wat_als(self, dagen=30):
        s = self.settings
        rijen = [r for r in self._details(dagen) if r.get("e") is not None]
        if len(rijen) < 96:
            return {"fout": "Nog te weinig kwartiergegevens voor een simulatie. Kom over een dag terug.",
                    "kwartieren": len(rijen)}
        heeft_batt = any("bl" in r for r in rijen)
        cap_nu = s.get("batterij_capaciteit_kwh") or 0.0
        p_kwh = max(s.get("batterij_max_w") or 3000, 500) / 1000 * 0.25
        tarief = s.get("cap_tarief") or 0.0
        n_dagen = len(rijen) / 96

        def kost(stromen):
            """stromen: lijst (q, afname, injectie, epex). Energiekost + capaciteitstarief (per maand, als jaargemiddelde)."""
            eur, pieken = 0.0, {}
            for q, a, i, e in stromen:
                eur += a * self.allin(e) - i * (self.injprijs(e) or 0.0)
                m = datetime.fromtimestamp(q).strftime("%Y-%m")
                pieken[m] = max(pieken.get(m, 0.0), a * 4000)
            cap = sum(max(w, FLUVIUS_MINIMUM_W) / 1000 * tarief / 12 for w in pieken.values()) * min(n_dagen / 30.4, len(pieken)) / max(len(pieken), 1)
            piek = max(pieken.values()) if pieken else 0
            return eur, cap, piek

        def simuleer(capaciteit):
            soc = capaciteit * 0.5
            uit = []
            for r in rijen:
                netto = r["a"] - r.get("i", 0.0) - r.get("bl", 0.0) + r.get("bo", 0.0)  # zonder batterij
                if capaciteit > 0:
                    if netto < 0:
                        laad = min(-netto, p_kwh, (capaciteit - soc) / 0.95)
                        soc += laad * 0.95
                        netto += laad
                    elif netto > 0:
                        lever = min(netto, p_kwh, (soc - capaciteit * 0.05) * 0.95)
                        if lever > 0:
                            soc -= lever / 0.95
                            netto -= lever
                uit.append((r["ts"], max(netto, 0.0), max(-netto, 0.0), r["e"]))
            return kost(uit)

        scenarios = []
        werkelijk = kost([(r["ts"], r["a"], r.get("i", 0.0), r["e"]) for r in rijen])
        opties = [("Zonder batterij", 0.0)]
        if heeft_batt and cap_nu:
            opties.append((f"Je batterij ({_komma(cap_nu, 1)} kWh), alleen eigen zonnestroom", cap_nu))
        basis = cap_nu if heeft_batt else 0.0
        opties += [(f"Batterij van {_komma(basis + 5, 0)} kWh", basis + 5), (f"Batterij van {_komma(basis + 10, 0)} kWh", basis + 10)]
        for naam, c in opties:
            eur, capk, piek = simuleer(c)
            scenarios.append({"naam": naam, "kwh": c, "energie_eur": round(eur, 2), "cap_eur": round(capk, 2),
                              "totaal_eur": round(eur + capk, 2), "piek_w": round(piek)})
        scenarios.insert(0, {"naam": "Werkelijk, met Kwartiermeester", "werkelijk": True, "energie_eur": round(werkelijk[0], 2),
                             "cap_eur": round(werkelijk[1], 2), "totaal_eur": round(werkelijk[0] + werkelijk[1], 2),
                             "piek_w": round(werkelijk[2])})
        for x in scenarios:
            x["per_jaar_eur"] = round(x["totaal_eur"] * 365 / n_dagen)
            x["verschil_jaar_eur"] = round(x["per_jaar_eur"] - scenarios[0]["per_jaar_eur"]) if not x.get("werkelijk") else 0
        return {"dagen": round(n_dagen, 1), "scenarios": scenarios, "heeft_batterij": heeft_batt,
                "per_kw_jaar_eur": round(tarief, 2), "doel_w": s.get("doel_w")}

    # ------------------------------------------------------------- prijzen van morgen
    def _morgen_melden(self, nu):
        if not self.settings.get("m_prijzen"):
            return
        d = datetime.fromtimestamp(nu)
        if d.hour < 13:
            return
        morgen = (d + timedelta(days=1)).date()
        sleutel = morgen.isoformat()
        if self._morgen_gemeld == sleutel:
            return
        start = datetime(morgen.year, morgen.month, morgen.day).timestamp()
        reeks = [(q, e, self.allin(e)) for q, e in self.prijzen.reeks(start, start + 86400) if e is not None]
        if len(reeks) < 88:
            return
        self._morgen_gemeld = sleutel

        def blok(n, beste):
            kandidaten = [(sum(x[2] for x in reeks[i:i + n]) / n, reeks[i][0]) for i in range(len(reeks) - n + 1)]
            return (min if beste else max)(kandidaten)
        goed_p, goed_t = blok(8, True)
        duur_p, duur_t = blok(4, False)
        gem = sum(x[2] for x in reeks) / len(reeks)
        neg = sum(1 for x in reeks if x[1] < 0)
        tijd = lambda t, uur: f"{datetime.fromtimestamp(t):%H:%M}–{datetime.fromtimestamp(t + uur * 3600):%H:%M}"
        tekst = (f"Goedkoopst {tijd(goed_t, 2)} (€ {_komma(goed_p, 3)}), duurst {tijd(duur_t, 1)} "
                 f"(€ {_komma(duur_p, 3)}). Gemiddeld € {_komma(gem, 3)}/kWh.")
        if neg:
            tekst += f" {neg // 4 if neg >= 4 else neg} {'uur' if neg >= 4 else 'kwartier'} negatieve prijs."
        self.gebeurtenis("Prijzen morgen: " + tekst)
        self.melding("prijzen", f"💡 Stroomprijzen {['ma', 'di', 'wo', 'do', 'vr', 'za', 'zo'][morgen.weekday()]} "
                                f"{morgen.day}/{morgen.month}", tekst, wacht_s=6 * 3600)

    # ------------------------------------------------------------- vakantiemodus
    def vakantie_aan(self):
        s = self.settings
        if not s.get("vakantie"):
            return False
        tot = s.get("vakantie_tot") or ""
        if tot and datetime.now().strftime("%Y-%m-%d") > tot:
            s["vakantie"] = False
            self.settings_bestand.bewaren(s)
            self.gebeurtenis("Vakantiemodus vanzelf uit (einddatum voorbij)")
            self.melding("problemen", "🏡 Welkom thuis", "De vakantiemodus staat weer uit: verbruikers en meldingen "
                         "werken zoals voordien.", wacht_s=60)
            return False
        return True

    # ------------------------------------------------------------- nieuwe versie
    def _download_tekst(self, naam):
        req = urllib.request.Request(UPDATE_URL + naam, headers={"User-Agent": "kwartiermeester/" + VERSIE,
                                                                 "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8", "replace")

    def update_controleren(self):
        if not self.settings.get("update_controle", True):
            self.update_beschikbaar = None
            return
        cfg = self._download_tekst("config.yaml")
        m = re.search(r'^version:\s*"?([\d.]+)"?', cfg, re.M)
        if not m:
            return
        nieuw = m.group(1)
        if _versie(nieuw) <= _versie(VERSIE):
            self.update_beschikbaar = None
            return
        punten = []
        try:
            log_tekst = self._download_tekst("CHANGELOG.md")
            for blok in re.split(r"^## ", log_tekst, flags=re.M)[1:]:
                kop, _, inhoud = blok.partition("\n")
                if _versie(kop) <= _versie(VERSIE):
                    break
                punten += [re.sub(r"\*\*|`", "", r[2:]).strip() for r in inhoud.splitlines() if r.startswith("- ")]
        except Exception as e:  # noqa: BLE001
            log.info("Wijzigingen ophalen: %s", e)
        self.update_beschikbaar = {"versie": nieuw, "punten": punten[:8]}
        if self._update_gemeld != nieuw:
            self._update_gemeld = nieuw
            kort = [p if len(p) < 110 else p[:107].rsplit(" ", 1)[0] + "…" for p in punten[:3]]
            tekst = f"Je hebt {VERSIE}." + ("".join("\n• " + p for p in kort) if kort else "") + \
                "\nBijwerken: Instellingen → Add-ons → Kwartiermeester."
            self.gebeurtenis(f"Nieuwe versie {nieuw} beschikbaar")
            self.melding("update", f"⬆️ Kwartiermeester {nieuw} is uit", tekst, wacht_s=3600)

    def analyse_status(self):
        s = self.settings
        return {"vakantie": bool(s.get("vakantie")), "vakantie_tot": s.get("vakantie_tot") or "",
                "update": self.update_beschikbaar}
