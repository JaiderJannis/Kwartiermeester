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

FLUVIUS_MINIMUM_W_A = 2500  # minimum maandpiek voor het capaciteitstarief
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


def _w(w):
    return f"{round(w or 0):,}".replace(",", ".") + " W"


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


def _datum_tijd(datum, tijd, fold=0):
    """fold=1: het tweede exemplaar van een uur dat bij de overgang naar wintertijd twee keer voorkomt."""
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
    return d.replace(hour=delen[0], minute=delen[1] if len(delen) > 1 else 0, fold=fold).timestamp()


class AnalyseMixin:
    # ------------------------------------------------------------- opslag
    def _analyse_init(self):
        self.update_beschikbaar = None
        self._update_gemeld = None
        self._morgen_gemeld = None
        self._det = None
        self.zon_voorspeld = {}
        self.zon_voorspeld_uur = {}   # dag -> {uur: kWh} (ruwe voorspelling, om per uur bij te stellen)
        self._zonu_cache = (0.0, None)
        self._zon_detail = False
        self._alarm_bezig = False
        self._week_gemeld = None
        self.backup_laatst = None
        self._zelfcontrole_gedaan = None
        self._profiel_cache = (0.0, None)
        self._zonf_cache = (0.0, 1.0, None)
        self.leer_factor = 1.0        # zelflerend netladen: × het berekende verbruik in de dure uren
        self.leer_historiek = []      # laatste beoordelingen [{dag, tekort, rest, factor}]
        self._leer_dag = None

    def _analyse_state(self):
        return {"update_gemeld": self._update_gemeld, "morgen_gemeld": self._morgen_gemeld,
                "zon_voorspeld": self.zon_voorspeld, "zon_voorspeld_uur": self.zon_voorspeld_uur, "alarm_bezig": self._alarm_bezig,
                "week_gemeld": self._week_gemeld, "backup_laatst": self.backup_laatst,
                "zelfcontrole_maand": self._zelfcontrole_gedaan,
                "leer_factor": self.leer_factor, "leer_historiek": self.leer_historiek[-30:], "leer_dag": self._leer_dag}

    def _analyse_herstel(self, st):
        st = st or {}
        self._update_gemeld = st.get("update_gemeld")
        self._morgen_gemeld = st.get("morgen_gemeld")
        self.zon_voorspeld = st.get("zon_voorspeld") or {}
        self.zon_voorspeld_uur = st.get("zon_voorspeld_uur") or {}
        self._alarm_bezig = bool(st.get("alarm_bezig"))
        self._week_gemeld = st.get("week_gemeld")
        self.backup_laatst = st.get("backup_laatst")
        self._zelfcontrole_gedaan = st.get("zelfcontrole_maand")
        try:
            self.leer_factor = min(max(float(st.get("leer_factor") or 1.0), 0.8), 1.5)
        except (TypeError, ValueError):
            self.leer_factor = 1.0
        self.leer_historiek = st.get("leer_historiek") or []
        self._leer_dag = st.get("leer_dag")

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
            self._det = {"q": q, "t": nu, "a": 0.0, "i": 0.0, "bl": 0.0, "bo": 0.0, "z": 0.0, "lp": 0.0,
                         "soc0": self.soc, "tellers": stand,
                         # kwartier half gemist (herstart) → de zonopbrengst ervan is onvolledig, zie zonalarm.py
                         "gat": nu - q > 90 and "zon" not in stand, "zb": self.zon_blind()}
            return
        if nu - d["t"] > 90 and "zon" not in d["tellers"] or not self.verbonden():
            d["gat"] = True
        if self.zon_blind():
            d["zb"] = True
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
        try:
            d["lp"] += max(self._lp_vermogen_schatting() or 0.0, 0.0) * dt / 3.6e6
        except Exception:  # noqa: BLE001
            pass

    def _detail_afsluiten(self, d, stand):
        rij = {k: round(d.get(k, 0.0), 4) for k in ("a", "i", "bl", "bo", "z", "lp")}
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
        if d.get("zb") or d.get("gat") and not ("zon" in oud and "zon" in stand):
            rij["zb"] = 1  # opbrengst zegt niets over de panelen (begrensd of niet volledig gemeten)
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
        k_ean = kolom("ean")
        if k_vd is None or k_vol is None:
            raise ValueError("Dit lijkt geen Fluvius-bestand. Kies in Mijn Fluvius bij Verbruikshistoriek "
                             "'Kwartiertotalen' en download als CSV.")
        afname, injectie = {}, {}
        lang = 0
        gezien = set()  # (datum, tijd, register): bij wintertijd komt 02:00–03:00 twee keer voor
        for rij in lezer:
            if len(rij) <= max(k_vd, k_vol):
                continue
            vol = _getal(rij[k_vol])
            if vol is None:
                continue
            tijd_txt = rij[k_vt] if k_vt is not None else ""
            reg_txt = rij[k_reg].lower() if k_reg is not None and len(rij) > k_reg else "afname"
            ean = rij[k_ean].strip() if k_ean is not None and len(rij) > k_ean else ""
            sleutel = (rij[k_vd].strip(), tijd_txt.strip(), reg_txt.strip(), ean)
            herhaald = sleutel in gezien
            gezien.add(sleutel)
            t0 = _datum_tijd(rij[k_vd], tijd_txt, fold=1 if herhaald else 0)
            if t0 is None:
                continue
            if herhaald and t0 == _datum_tijd(rij[k_vd], tijd_txt):
                continue  # echt dubbele regel (geen zomer/wintertijd): niet twee keer optellen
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
            tarief = self.cap_tarief_voor(x["maand"][:4])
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

    # ------------------------------------------------------------- verbruiksprofiel
    @staticmethod
    def _feestdagen(jaar):
        """Wettelijke feestdagen in België (tellen als weekend voor het verbruiksprofiel)."""
        a, b, c = jaar % 19, jaar // 100, jaar % 100
        d, e = b // 4, b % 4
        f = (b + 8) // 25
        g = (b - f + 1) // 3
        h = (19 * a + b - d - g + 15) % 30
        i, k = c // 4, c % 4
        l_ = (32 + 2 * e + 2 * i - h - k) % 7
        m = (a + 11 * h + 22 * l_) // 451
        maand = (h + l_ - 7 * m + 114) // 31
        dag = ((h + l_ - 7 * m + 114) % 31) + 1
        pasen = datetime(jaar, maand, dag)
        vast = [(1, 1), (5, 1), (7, 21), (8, 15), (11, 1), (11, 11), (12, 25)]
        uit = {datetime(jaar, mm, dd).strftime("%Y-%m-%d") for mm, dd in vast}
        for n in (1, 39, 50):  # Paasmaandag, Hemelvaart, Pinkstermaandag
            uit.add((pasen + timedelta(days=n)).strftime("%Y-%m-%d"))
        return uit

    def _vrije_dag(self, ts):
        d = datetime.fromtimestamp(ts)
        return d.weekday() >= 5 or d.strftime("%Y-%m-%d") in self._feestdagen(d.year)

    @staticmethod
    def _huis_kwh(r):
        return r["a"] - r.get("i", 0.0) + r["z"] - r.get("bl", 0.0) + r.get("bo", 0.0) - r.get("lp", 0.0)

    def _profiel(self, nu):
        """Huisverbruik (zonder auto) in kWh per kwartier, geleerd uit de laatste 6 weken:
        - per uur, apart voor werkdagen en voor weekend/feestdagen (mediaan);
        - plus hoe je verbruik per dag meegaat met de buitentemperatuur (verwarming, airco's).
        Geeft {"w": {uur: kWh}, "v": {uur: kWh}, "alle": {uur: kWh}, "temp": {...} of None}."""
        t, prof = self._profiel_cache
        if prof is not None and nu - t < 3 * 3600:
            return prof
        per = {"w": {}, "v": {}, "alle": {}}
        per_dag = {}
        for r in self.db.details(nu - 42 * 86400):
            if "z" not in r:
                continue  # zonder zonnemeting kennen we het huisverbruik niet
            huis = self._huis_kwh(r)
            if huis < 0 or huis > 4:
                continue
            uur = datetime.fromtimestamp(r["ts"]).hour
            soort = "v" if self._vrije_dag(r["ts"]) else "w"
            per[soort].setdefault(uur, []).append(huis)
            per["alle"].setdefault(uur, []).append(huis)
            dag = datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d")
            x = per_dag.setdefault(dag, [0.0, 0])
            x[0] += huis
            x[1] += 1

        def mediaan(d, minimum):
            uit = {}
            for uur, l in d.items():
                if len(l) >= minimum:
                    l.sort()
                    uit[uur] = l[len(l) // 2]
            return uit
        prof = {"alle": mediaan(per["alle"], 7 * 4), "w": mediaan(per["w"], 5 * 4), "v": mediaan(per["v"], 4 * 4),
                "temp": None}
        if len(prof["alle"]) < 20:
            prof = {"alle": {}, "w": {}, "v": {}, "temp": None}
        # Verbruik per dag tegenover de gemiddelde buitentemperatuur (alleen volledige dagen)
        try:
            temps = {d["dag"]: d.get("temp_gem") for d in self.db.kosten_dagen(
                datetime.fromtimestamp(nu - 42 * 86400).strftime("%Y-%m-%d"))}
        except Exception:  # noqa: BLE001
            temps = {}
        # Werkdag en vrije dag verbruiken anders: eerst elke dag delen door het gemiddelde van zijn soort,
        # dan pas kijken hoe dat meegaat met de temperatuur.
        volledig = {d: k for d, (k, n) in per_dag.items() if n >= 88 and temps.get(d) is not None}
        soort_gem = {}
        for soort in (True, False):
            l = [k for d, k in volledig.items() if self._vrije_dag(datetime.strptime(d, "%Y-%m-%d").timestamp() + 43200) == soort]
            soort_gem[soort] = sum(l) / len(l) if l else None
        paren = []
        for d, k in volledig.items():
            g = soort_gem[self._vrije_dag(datetime.strptime(d, "%Y-%m-%d").timestamp() + 43200)]
            if g:
                paren.append((temps[d], k / g))
        if len(paren) >= 14:
            xs, ys = [p[0] for p in paren], [p[1] for p in paren]
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            sxx = sum((x - mx) ** 2 for x in xs)
            sxy = sum((x - mx) * (y - my) for x, y in paren)
            syy = sum((y - my) ** 2 for y in ys)
            if sxx > 20 and syy > 0:
                helling = sxy / sxx                      # relatief verbruik per °C (−0,02 = 2 % meer per graad kouder)
                r2 = sxy * sxy / (sxx * syy)
                if r2 >= 0.25 and abs(helling) * 5 >= 0.08:  # 5 °C verschil = minstens 8 % meer of minder
                    gem_dag = sum(volledig.values()) / len(volledig)
                    prof["temp"] = {"helling_rel": round(helling, 4), "helling": round(helling * gem_dag, 2),
                                    "gem_temp": round(mx, 1), "r2": round(r2, 2), "dagen": len(paren)}
        self._profiel_cache = (nu, prof)
        return prof

    def _temp_verwacht(self, q, nu):
        """Verwachte gemiddelde buitentemperatuur op de dag van q: weervoorspelling als die er is, anders nu."""
        dag = datetime.fromtimestamp(q).strftime("%Y-%m-%d")
        vs = getattr(self, "temp_voorspelling", None) or {}
        if dag in vs:
            return vs[dag]
        return getattr(self, "buiten_temp", None)

    def _temp_voorspelling_ophalen(self, nu, forceer=False):
        """Dagtemperaturen uit een weather-entiteit (weather.get_forecasts), elke 3 uur.
        Eerst de dagvoorspelling; geeft de weerdienst die niet, dan het gemiddelde van de uurvoorspelling."""
        ent = self.settings.get("entiteit_buitentemp") or ""
        if not ent.startswith("weather.") or (not forceer and nu - getattr(self, "_tvs_t", 0) < 3 * 3600):
            return
        self._tvs_t = nu

        def vraag(soort):
            antw = self.ha._req("POST", "/api/services/weather/get_forecasts?return_response",
                                {"entity_id": ent, "type": soort}) or {}
            return ((antw.get("service_response") or antw).get(ent) or {}).get("forecast") or []
        try:
            vs = {}
            for f in vraag("daily"):
                hoog, laag = f.get("temperature"), f.get("templow")
                if hoog is None:
                    continue
                gem = (float(hoog) + float(laag)) / 2 if laag is not None else float(hoog) - 3
                vs[datetime.fromtimestamp(_tijd(f["datetime"])).strftime("%Y-%m-%d")] = round(gem, 1)
            if len(vs) < 2:
                per_dag = {}
                for f in vraag("hourly"):
                    if f.get("temperature") is None:
                        continue
                    dag = datetime.fromtimestamp(_tijd(f["datetime"])).strftime("%Y-%m-%d")
                    per_dag.setdefault(dag, []).append(float(f["temperature"]))
                vs.update({d: round(sum(l) / len(l), 1) for d, l in per_dag.items() if len(l) >= 12})
            if vs:
                self.temp_voorspelling = vs
                self.temp_voorspelling_fout = None
            else:
                self.temp_voorspelling_fout = f"{ent} gaf geen voorspelling"
        except Exception as e:  # noqa: BLE001
            self.temp_voorspelling_fout = str(e)[:200]
            log.info("Weervoorspelling ophalen mislukt: %s", e)

    def _temp_factor(self, q, nu, prof):
        tp = prof.get("temp")
        t = self._temp_verwacht(q, nu) if tp else None
        if not tp or t is None:
            return 1.0
        return min(max(1 + tp["helling_rel"] * (t - tp["gem_temp"]), 0.7), 1.6)

    def huis_kwh_op(self, q, nu):
        prof = self._profiel(nu)
        uur = datetime.fromtimestamp(q).hour
        eigen = prof["v" if self._vrije_dag(q) else "w"].get(uur)
        w = eigen if eigen is not None else prof["alle"].get(uur)
        if w is None:
            return self.huis_kwh_per_kwartier(nu)
        return min(max(w * self._temp_factor(q, nu, prof), 0.02), 1.5)

    # ------------------------------------------------------------- advies piekdoel
    def piekdoel_advies(self):
        """Wat kost het capaciteitstarief per jaar bij elk maanddoel, en hoeveel autoladen moet je daarvoor verschuiven?
        Alleen het laden van de auto telt als verschuifbaar; het verbruik van het huis zelf niet."""
        s, nu = self.settings, time.time()
        c = getattr(self, "_advies_cache", None)
        if c and nu - c[0] < 3600 and c[1] == (s.get("cap_tarief"), s.get("doel_w")):
            return c[2]
        uit = self._piekdoel_advies(s, nu)
        self._advies_cache = (nu, (s.get("cap_tarief"), s.get("doel_w")), uit)
        return uit

    def _piekdoel_advies(self, s, nu):
        kw = self.db.kwartieren(nu - 365 * 86400)
        if len(kw) < 30 * 96:
            return {"genoeg": False, "dagen": round(len(kw) / 96)}
        auto = {r["ts"]: r.get("lp", 0.0) * 4000 for r in self.db.details(nu - 365 * 86400) if r.get("lp")}
        maanden = {}
        for r in kw:
            ts, w = r["ts"], r["gem_w"]
            if w is None:
                continue
            m = datetime.fromtimestamp(ts).strftime("%Y-%m")
            maanden.setdefault(m, []).append((w, min(auto.get(ts, 0.0), max(w, 0.0))))
        maanden = {m: l for m, l in maanden.items() if len(l) >= 20 * 96}
        if not maanden:
            return {"genoeg": False, "dagen": round(len(kw) / 96)}
        tarief = s.get("cap_tarief") or 0.0
        huis_piek = max(max(w - a for w, a in l) for l in maanden.values())
        echt = sum(max(max(w for w, _ in l), FLUVIUS_MINIMUM_W_A) for l in maanden.values()) / len(maanden)
        hoogste = max(max(w for w, _ in l) for l in maanden.values())
        uit = []
        d = FLUVIUS_MINIMUM_W_A
        while d <= max(hoogste, FLUVIUS_MINIMUM_W_A) + 1:
            pieken, verschoven, haalbaar = [], 0.0, True
            for l in maanden.values():
                p = 0.0
                for w, a in l:
                    bereikt = min(w, max(d, w - a))   # de auto mag zakken tot 0, het huis niet
                    p = max(p, bereikt)
                    verschoven += max(w - bereikt, 0.0) * 0.25 / 1000
                pieken.append(max(p, FLUVIUS_MINIMUM_W_A))
                haalbaar &= p <= d + 1
            gem = sum(pieken) / len(pieken)
            uit.append({"doel_w": int(d), "gem_piek_w": round(gem), "kost_jaar": round(gem / 1000 * tarief) if tarief else None,
                        "verschuiven_kwh_maand": round(verschoven / len(maanden), 1), "haalbaar": haalbaar})
            d += 500
        huidig = s.get("doel_w")
        for x in uit:  # t.o.v. wat je het voorbije jaar echt betaalde
            x["verschil_jaar"] = round(x["gem_piek_w"] / 1000 * tarief - echt / 1000 * tarief) if tarief else None
        laagst_haalbaar = next((x["doel_w"] for x in uit if x["haalbaar"]), None)
        return {"genoeg": True, "maanden": len(maanden), "tarief": tarief, "huidig_doel_w": huidig,
                "echte_gem_piek_w": round(echt), "echte_kost_jaar": round(echt / 1000 * tarief) if tarief else None,
                "huis_piek_w": round(huis_piek), "laagst_haalbaar_w": laagst_haalbaar, "doelen": uit}

    # ------------------------------------------------------------- zelflerend netladen
    def _netladen_leren(self, nu):
        """Elke nacht na middernacht: had het netladen van de vorige nacht genoeg geladen voor de dure uren?
        - Batterij leeg terwijl het duur was (stroom van het net) → volgende keer meer laden.
        - Om middernacht nog veel over, zonder tekort → volgende keer wat minder.
        Past leer_factor aan (0,8–1,5), waarmee het verbruik in de dure uren vermenigvuldigd wordt."""
        s = self.settings
        d = datetime.fromtimestamp(nu)
        if d.hour != 0 or d.minute < 5 or not s.get("bat_netladen") or not s.get("bat_slim", True):
            return
        gisteren = (d - timedelta(days=1)).strftime("%Y-%m-%d")
        if self._leer_dag == gisteren:
            return
        self._leer_dag = gisteren
        middernacht = d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        begin = middernacht - 86400
        rijen = [r for r in self.db.details(begin) if r["ts"] < middernacht and "s1" in r and "e" in r]
        if len(rijen) < 80:
            return
        nacht = [r for r in rijen if r["ts"] < begin + 7 * 3600]
        dag = [r for r in rijen if r["ts"] >= begin + 7 * 3600]
        # Werd er die nacht van het net geladen? (batterij laadt, geen zon)
        geladen = sum(r.get("bl", 0.0) for r in nacht if r.get("z", 0.0) < 0.02 and r.get("a", 0.0) > r.get("bl", 0.0) * 0.8)
        if geladen < 0.5 or not dag:
            return
        factor_v = 1 - s.get("bat_min_verschil", 25) / 100
        goedkoopst = min(self.allin(r["e"]) for r in nacht)
        drempel = (goedkoopst + s.get("bat_slijtage", 0.0)) / max(factor_v, 0.1)
        min_soc = s["bat_min_soc"]
        tekort = sum(r.get("a", 0.0) for r in dag
                     if r["s1"] <= min_soc + 2 and self.allin(r["e"]) >= drempel and not r.get("lp"))
        cap = s["batterij_capaciteit_kwh"]
        rest = max(rijen[-1]["s1"] - min_soc, 0) / 100 * cap
        oud = self.leer_factor
        if tekort >= 0.5:
            stap = min(max(tekort / max(geladen, 1.0) * 0.5, 0.03), 0.15)
            self.leer_factor = min(oud + stap, 1.5)
            reden = f"{tekort:.1f} kWh van het net in dure uren met een lege batterij"
        elif rest >= 0.15 * cap:
            self.leer_factor = max(oud - 0.05, 0.8)
            reden = f"om middernacht nog {rest:.1f} kWh over"
        else:
            reden = "goed ingeschat"
        self.leer_historiek = (self.leer_historiek + [{"dag": gisteren, "geladen": round(geladen, 1), "tekort": round(tekort, 1),
                                                       "rest": round(rest, 1), "factor": round(self.leer_factor, 2)}])[-30:]
        if abs(self.leer_factor - oud) >= 0.005:
            self._bat_cache = None
            self.gebeurtenis(f"Zelflerend netladen: {reden} → laadt voortaan {self.leer_factor * 100:.0f} % van het berekende "
                             f"verbruik in de dure uren (was {oud * 100:.0f} %)")

    # ------------------------------------------------------------- groen laden (hernieuwbaar aandeel)
    GROEN_URL = "https://api.energy-charts.info/signal?country=be"

    def groen_ophalen(self):
        """Voorspelling van het aandeel hernieuwbare stroom op het Belgische net (energy-charts.info, CC BY 4.0).
        Bewaart per kwartier (aandeel %, signaal 0 rood / 1 geel / 2 groen; -1 = congestie)."""
        req = urllib.request.Request(self.GROEN_URL, headers={"User-Agent": "kwartiermeester"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read())
        punten = []
        if isinstance(data.get("unix_seconds"), list):          # v1: kolommen
            for i, t in enumerate(data["unix_seconds"]):
                aandeel = (data.get("share") or [None] * (i + 1))[i]
                sig = (data.get("signal") or [None] * (i + 1))[i]
                punten.append((int(t), aandeel, sig))
        elif isinstance(data.get("data"), list):                 # v2: rijen met timestamp + values
            for rij in data["data"]:
                t = rij.get("timestamp")
                try:
                    t = int(t) if isinstance(t, (int, float)) else int(datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp())
                except ValueError:
                    continue
                w = rij.get("values") or {}
                aandeel = next((v for k, v in w.items() if "share" in k or "ren" in k), None)
                sig = next((v for k, v in w.items() if "signal" in k), None)
                punten.append((t, aandeel, sig))
        punten = [(t, float(a), None if sg is None else int(sg)) for t, a, sg in punten if isinstance(a, (int, float))]
        if len(punten) < 4:
            raise ValueError("geen voorspelling van het hernieuwbare aandeel ontvangen")
        punten.sort()
        stap = min(b[0] - a[0] for a, b in zip(punten, punten[1:]) if b[0] > a[0]) if len(punten) > 1 else 3600
        groen = {}
        for t, a, sg in punten:
            for q in range(t - t % KWARTIER, t + max(stap, KWARTIER), KWARTIER):
                groen.setdefault(q, (round(a, 1), sg))
        self.groen = groen
        self.groen_t = time.time()
        return len(groen)

    def groen_op(self, q):
        return (getattr(self, "groen", None) or {}).get(q)

    def groen_info(self, nu):
        g = getattr(self, "groen", None) or {}
        if not g:
            return None
        q0 = (int(nu) // KWARTIER) * KWARTIER
        nu_g = g.get(q0)
        later = sorted((q, v[0]) for q, v in g.items() if q0 <= q < q0 + 24 * 3600)
        beste = max(later, key=lambda x: x[1]) if later else None
        return {"nu": nu_g[0] if nu_g else None, "signaal": nu_g[1] if nu_g else None,
                "beste": {"q": beste[0], "aandeel": beste[1]} if beste else None,
                "reeks": [[q, a] for q, a in later[::4]]}

    # ------------------------------------------------------------- contracten vergelijken
    @staticmethod
    def _is_nacht(ts):
        """Tweevoudig uurtarief (Fluvius): nacht = 22–7 u op weekdagen en het hele weekend."""
        d = datetime.fromtimestamp(ts)
        return d.weekday() >= 5 or d.hour >= 22 or d.hour < 7

    def contract_vergelijken(self, dagen=90):
        """Wat had je betaald met andere contracten, met je eigen kwartierverbruik?
        Prijzen all-in per kWh (energie + netkosten + heffingen + btw), zoals in de V-test van de VREG.
        Het capaciteitstarief is voor elk contract hetzelfde en telt niet mee."""
        s = self.settings
        nu = time.time()
        rijen = [r for r in self.db.details(nu - dagen * 86400) if "e" in r and "a" in r]
        if len(rijen) < 96:
            return {"genoeg": False, "dagen_data": round(len(rijen) / 96, 1)}
        periode_d = len(rijen) / 96
        afname = sum(r["a"] for r in rijen)
        injectie = sum(r.get("i", 0.0) for r in rijen)
        nacht_a = sum(r["a"] for r in rijen if self._is_nacht(r["ts"]))
        nacht_i = sum(r.get("i", 0.0) for r in rijen if self._is_nacht(r["ts"]))
        c = self.actief_contract(nu) or {}
        dyn = sum(r["a"] * self.allin(r["e"]) for r in rijen) - sum(r.get("i", 0.0) * (self.injprijs(r["e"]) or 0.0) for r in rijen)
        dyn += (c.get("vaste_kost") or 0.0) * periode_d / 365
        # Wat als je met hetzelfde dynamische contract niets had gestuurd? Gemiddelde prijs × verbruik:
        gem = sum(self.allin(r["e"]) for r in rijen) / len(rijen)
        uit = {"genoeg": True, "dagen_data": round(periode_d, 1), "afname_kwh": round(afname, 1),
               "injectie_kwh": round(injectie, 1), "nacht_aandeel": round(nacht_a / afname * 100) if afname else 0,
               "huidig": {"naam": c.get("naam") or "Je huidige contract", "kosten": round(dyn, 2),
                          "per_jaar": round(dyn / periode_d * 365), "gem_prijs": round(dyn / afname, 4) if afname else None},
               "gem_dyn_prijs": round(gem, 4),
               "betaalde_prijs": round(sum(r["a"] * self.allin(r["e"]) for r in rijen) / afname, 4) if afname else None,
               "alternatieven": []}
        for alt in s.get("vergelijk_contracten") or []:
            dag_p = alt.get("prijs_dag") or 0.0
            nacht_p = alt.get("prijs_nacht") or dag_p
            inj = alt.get("injectie") or 0.0
            k = ((afname - nacht_a) * dag_p + nacht_a * nacht_p - injectie * inj
                 + (alt.get("vaste_kost") or 0.0) * periode_d / 365)
            uit["alternatieven"].append({"naam": alt.get("naam") or "Ander contract", "kosten": round(k, 2),
                                         "per_jaar": round(k / periode_d * 365),
                                         "verschil_per_jaar": round((k - dyn) / periode_d * 365)})
        uit["alternatieven"].sort(key=lambda x: x["kosten"])
        return uit

    # ------------------------------------------------------------- batterijvoorspelling
    def bat_voorspelling(self, nu, uren=36):
        """Simuleert per kwartier de komende uren: batterij-%, verbruik, zon, net en kosten,
        met het plan van Kwartiermeester (netladen, sparen) en – ter vergelijking – zonder sturing."""
        cache = getattr(self, "_voorsp_cache", None)
        if cache and nu - cache[0] < 300:
            return cache[1]
        s = self.settings
        q0 = (int(nu) // KWARTIER) * KWARTIER
        reeks = [(q, self.allin(p), self.injprijs(p)) for q, p in self.prijzen.reeks(q0, q0 + uren * 3600)]
        reeks = [r for r in reeks if r[1] is not None]
        if len(reeks) < 8 or self.soc is None:
            uit = None
            self._voorsp_cache = (nu, uit)
            return uit
        cap = max(s["batterij_capaciteit_kwh"], 0.5)
        min_kwh = s["bat_min_soc"] / 100 * cap
        max_laad = s["batterij_max_w"] / 1000 * 0.25           # kWh per kwartier
        net_laad = min(s["batterij_max_w"], self.netladen_max_w or s["batterij_max_w"]) / 1000 * 0.25
        netlaad_q = set(self.bat_laad_kwartieren(nu)) if s.get("bat_netladen") else set()
        if s.get("bat_netladen_nu"):
            netlaad_q |= {q for q, _, _ in reeks[:16]}
        doel_kwh = (s["bat_doel_soc"] if s.get("bat_netladen_nu") else self.bat_doel_effectief(nu)[0]) / 100 * cap
        plan_auto = set(self.auto_verwacht(nu) if self.samen_aan() else self.plan_kwartieren)
        bat_w = (self.bat_laad_plan or {}).get("w") or {}      # gepland vermogen per kwartier (samen plannen)
        sp = self.spaar_plan(nu) if s.get("bat_sparen") else {}
        dure = set(sp.get("dure") or [])
        eerste_laad = min((q for q in netlaad_q if q > q0), default=None)
        grens = min((p for q, p, _ in reeks if q in dure), default=None)
        zon_q = {}
        for q, _, _ in reeks:
            try:
                zon_q[q] = max(self.zon_kwh_tussen(q, q + KWARTIER), 0.0)
            except Exception:  # noqa: BLE001
                zon_q[q] = 0.0

        def simuleer(met_sturing):
            kwh = self.soc / 100 * cap
            uit, kosten, afname, injectie, geladen_net = [], 0.0, 0.0, 0.0, 0.0
            for q, p, ip in reeks:
                huis = self.huis_kwh_op(q, nu)
                zon = zon_q[q]
                bat = 0.0                                       # + = laden, − = ontladen (kWh)
                overschot = zon - huis
                netladen = met_sturing and q in netlaad_q and kwh < doel_kwh
                if netladen:
                    bat = min(net_laad, bat_w[q] / 4000 if q in bat_w else net_laad, (doel_kwh - kwh) / 0.95)
                elif overschot > 0:
                    bat = min(overschot, max_laad, (cap - kwh) / 0.95)
                else:
                    mag = s.get("bat_bron", "auto") != "net" or not met_sturing
                    if met_sturing and mag and dure and grens is not None and (eerste_laad is None or q < eerste_laad):
                        # sparen: alleen leveren in de dure kwartieren (of als de prijs er dicht bij ligt)
                        mag = q in dure or p > grens * (1 - s.get("bat_spaar_verschil", 20) / 100)
                    if met_sturing and q in plan_auto:
                        mag = False                              # auto laadt: batterij levert niet aan de auto
                    if mag:
                        bat = -min(-overschot, max_laad, max(kwh - min_kwh, 0.0) * 0.95)
                kwh += bat * 0.95 if bat > 0 else bat / 0.95
                kwh = min(max(kwh, 0.0), cap)
                net = huis - zon + bat                           # + = afname, − = injectie
                a, i = max(net, 0.0), max(-net, 0.0)
                kosten += a * p - i * (ip or 0.0)
                afname += a
                injectie += i
                if netladen:
                    geladen_net += bat
                uit.append({"q": q, "soc": round(kwh / cap * 100, 1), "huis": round(huis * 4000), "zon": round(zon * 4000),
                            "bat": round(bat * 4000), "net": round(net * 4000), "prijs": round(p, 4), "laden": netladen})
            return uit, {"kosten": round(kosten, 2), "afname_kwh": round(afname, 1), "injectie_kwh": round(injectie, 1),
                         "netladen_kwh": round(geladen_net, 1), "eind_kwh": round(kwh, 2)}

        gem = sum(p for _, p, _ in reeks) / len(reeks)
        kwarten, tot = simuleer(True)
        _, zonder = simuleer(False)
        laagste = min(kwarten, key=lambda x: x["soc"])
        uit = {"kwartieren": kwarten, "totaal": tot, "zonder": zonder,
               # Eerlijk vergelijken: wat er op het einde nog in de batterij zit, is ook geld waard
               # (tegen de gemiddelde prijs, min het ontlaadverlies).
               "besparing": round((zonder["kosten"] - zonder["eind_kwh"] * gem * 0.95)
                                  - (tot["kosten"] - tot["eind_kwh"] * gem * 0.95), 2),
               "laagste": {"q": laagste["q"], "soc": laagste["soc"]},
               "eind_soc": kwarten[-1]["soc"], "tot": reeks[-1][0] + KWARTIER, "t": int(nu)}
        self._voorsp_cache = (nu, uit)
        return uit

    def huis_profiel_info(self):
        nu = time.time()
        prof = self._profiel(nu)
        alle = prof.get("alle") if prof else None
        if not alle:
            return None
        uit = {"uren": {str(u): round(w * 4000) for u, w in sorted(alle.items())},
               "hoogste_uur": max(alle, key=alle.get), "laagste_uur": min(alle, key=alle.get),
               "apart": bool(prof["w"]) and bool(prof["v"]), "temp": prof.get("temp")}
        if prof["w"] and prof["v"]:
            uit["werkdag_kwh"] = round(sum(prof["w"].get(u, alle.get(u, 0)) for u in range(24)) * 4, 1)
            uit["vrij_kwh"] = round(sum(prof["v"].get(u, alle.get(u, 0)) for u in range(24)) * 4, 1)
        if prof.get("temp"):
            morgen = nu + 86400
            uit["morgen_factor"] = round(self._temp_factor(morgen, nu, prof), 2)
            uit["morgen_temp"] = self._temp_verwacht(morgen, nu)
        return uit

    # ------------------------------------------------------------- zonnevoorspelling bijstellen
    def _zon_bijhouden(self, nu):
        """Bewaart elke avond de voorspelling voor morgen (en 's ochtends voor vandaag, als die nog ontbreekt)."""
        d = datetime.fromtimestamp(nu)
        if d.hour >= 20 and getattr(self, "zon_morgen_ruw", None) is not None:
            morgen = (d + timedelta(days=1)).strftime("%Y-%m-%d")
            if morgen not in self.zon_voorspeld:
                self.zon_voorspeld[morgen] = round(self.zon_morgen_ruw, 2)
        if d.hour < 7 and getattr(self, "zon_vandaag_rest_ruw", None) is not None:
            vandaag = d.strftime("%Y-%m-%d")
            self.zon_voorspeld.setdefault(vandaag, round(self.zon_vandaag_rest_ruw, 2))
        # Ook per uur bewaren (als de voorspelling detail per uur/halfuur heeft), om per uur bij te stellen:
        # schaduw van een boom 's ochtends of een gevel die 's avonds zon vangt, ziet een daggemiddelde niet.
        for dag_dt, mag in ((d + timedelta(days=1), d.hour >= 20), (d, d.hour < 7)):
            dag = dag_dt.strftime("%Y-%m-%d")
            if mag and dag not in self.zon_voorspeld_uur:
                begin = dag_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
                try:
                    uren = {str(u): round(self.zon_kwh_tussen(begin + u * 3600, begin + (u + 1) * 3600, ruw=True), 3)
                            for u in range(4, 23)}
                except Exception:  # noqa: BLE001
                    uren = {}
                if self._zon_detail and sum(uren.values()) >= 0.5:
                    self.zon_voorspeld_uur[dag] = uren
        grens = (d - timedelta(days=60)).strftime("%Y-%m-%d")
        self.zon_voorspeld = {k: v for k, v in self.zon_voorspeld.items() if k >= grens}
        self.zon_voorspeld_uur = {k: v for k, v in self.zon_voorspeld_uur.items() if k >= grens}

    def zon_correctie_info(self):
        nu = time.time()
        t, f, info = self._zonf_cache
        if nu - t < 3600:
            return info
        dagen = {d["dag"]: d for d in self.db.kosten_dagen((datetime.fromtimestamp(nu) - timedelta(days=21)).strftime("%Y-%m-%d"))}
        vandaag = datetime.fromtimestamp(nu).strftime("%Y-%m-%d")
        paren = [(v, dagen[k]["zon_kwh"]) for k, v in self.zon_voorspeld.items()
                 if k != vandaag and k in dagen and dagen[k].get("zon_kwh") is not None and v >= 1]
        info = None
        uren = self.zon_uurfactoren() if self.settings.get("zon_correctie", True) else None
        if len(paren) >= 5:
            voorspeld, echt = sum(p[0] for p in paren), sum(p[1] for p in paren)
            ruw = echt / voorspeld if voorspeld else 1.0
            info = {"dagen": len(paren), "voorspeld_kwh": round(voorspeld, 1), "echt_kwh": round(echt, 1),
                    "verhouding": round(ruw, 3), "factor": round(min(max(ruw, 0.5), 1.5), 3)}
        if info is not None and uren:
            info["uren"] = {str(u): v for u, v in sorted(uren.items())}
        self._zonf_cache = (nu, (info or {}).get("factor", 1.0), info)
        return info

    def zon_uurfactoren(self):
        """Verhouding echt/voorspeld per uur van de dag (laatste 30 dagen). Alleen uren met genoeg zon en dagen."""
        nu = time.time()
        t, f = self._zonu_cache
        if nu - t < 3600:
            return f
        vandaag = datetime.fromtimestamp(nu).strftime("%Y-%m-%d")
        dagen = sorted(k for k in self.zon_voorspeld_uur if k < vandaag)[-30:]
        echt = {}
        if dagen:
            begin = datetime.strptime(dagen[0], "%Y-%m-%d").timestamp()
            for r in self.db.details(begin):
                if "z" in r:
                    d = datetime.fromtimestamp(r["ts"])
                    echt.setdefault(d.strftime("%Y-%m-%d"), {}).setdefault(d.hour, 0.0)
                    echt[d.strftime("%Y-%m-%d")][d.hour] += r["z"]
        som_v, som_e, n = {}, {}, {}
        for dag in dagen:
            if dag not in echt or sum(echt[dag].values()) < 0.3:
                continue  # geen zonnemeting die dag
            for u_str, v in self.zon_voorspeld_uur[dag].items():
                u = int(u_str)
                som_v[u] = som_v.get(u, 0.0) + v
                som_e[u] = som_e.get(u, 0.0) + echt[dag].get(u, 0.0)
                n[u] = n.get(u, 0) + 1
        f = {u: round(min(max(som_e[u] / som_v[u], 0.3), 1.7), 3)
             for u in som_v if n[u] >= 5 and som_v[u] >= 1.0}
        f = f if len(f) >= 3 else None
        self._zonu_cache = (nu, f)
        return f

    def zon_factor(self):
        if not self.settings.get("zon_correctie", True):
            return 1.0
        info = self.zon_correctie_info()
        return info["factor"] if info else 1.0

    # ------------------------------------------------------------- prijsalarm
    def _prijsalarm(self, nu):
        s = self.settings
        grens = s.get("prijs_alarm") or 0.0
        prijs = self.prijs_nu(nu)
        if not grens or prijs is None:
            self._alarm_bezig = False
            return
        if prijs <= grens and not self._alarm_bezig:
            self._alarm_bezig = True
            q = (int(nu) // KWARTIER) * KWARTIER
            tot = q
            while True:
                e = self.prijzen.epex_op(tot + KWARTIER)
                if e is None or self.allin(e) > grens:
                    break
                tot += KWARTIER
            tekst = (f"Stroom kost nu € {_komma(prijs, 3)}/kWh, onder je grens van € {_komma(grens, 3)}, "
                     f"tot ± {datetime.fromtimestamp(tot + KWARTIER):%H:%M}. Goed moment voor de vaatwasser of de oven.")
            self.gebeurtenis("Prijsalarm: " + tekst)
            self.melding("prijsalarm", "💰 Stroom is nu goedkoop", tekst, wacht_s=2 * 3600)
        elif prijs > grens * 1.03:
            self._alarm_bezig = False

    # ------------------------------------------------------------- weekrapport
    def _weekrapport(self, nu):
        """Zondagavond (19 u): de week van maandag tot nu, en wat er morgen aankomt."""
        s = self.settings
        d = datetime.fromtimestamp(nu)
        if not s.get("m_weekrapport") or d.weekday() != 6 or d.hour < 19:
            return
        maandag = (d - timedelta(days=6)).strftime("%Y-%m-%d")
        if self._week_gemeld == maandag:
            return
        self._week_gemeld = maandag
        zondag = d.strftime("%Y-%m-%d")
        vorige = (d - timedelta(days=13)).strftime("%Y-%m-%d")
        alle = self.db.kosten_dagen(vorige)
        deze = [x for x in alle if maandag <= x["dag"] <= zondag]
        ervoor = [x for x in alle if x["dag"] < maandag]
        if not deze:
            return
        a, b = self._optellen(deze), self._optellen(ervoor) if ervoor else None
        begin = datetime.strptime(maandag, "%Y-%m-%d").timestamp()
        kw = [r for r in self.db.kwartieren(begin) if r["ts"] < begin + 7 * 86400]
        piek = max(kw, key=lambda r: r["gem_w"]) if kw else None

        def vgl(x, y, eenheid="€"):
            if y is None:
                return ""
            v = x - y
            return f" ({'+' if v >= 0 else '−'}{eenheid} {_komma(abs(v), 2) if eenheid == '€' else _komma(abs(v), 0)} t.o.v. vorige week)"
        regels = []
        if piek:
            regels.append(f"Hoogste kwartier: {_w(piek['gem_w'])} ({datetime.fromtimestamp(piek['ts']):%a %H:%M})".replace(
                "Mon", "ma").replace("Tue", "di").replace("Wed", "wo").replace("Thu", "do").replace("Fri", "vr").replace("Sat", "za").replace("Sun", "zo"))
        try:
            mp = self.maandpiek_w(nu)
            if mp:
                regels.append(f"Maandpiek tot nu: {_w(mp)} (doel {_w(self.doel_w(nu))})")
        except Exception:  # noqa: BLE001
            pass
        regels.append(f"Van het net: {_komma(a['afname_kwh'], 0)} kWh – netto € {_komma(a['netto_eur'], 2)}"
                      + vgl(a["netto_eur"], b["netto_eur"] if b else None))
        regels.append(f"Opgeleverd door zon, batterij en slim laden: € {_komma(a['besparing_eur'], 2)}")
        if a.get("auto_kwh"):
            regels.append(f"Auto: {_komma(a['auto_kwh'], 0)} kWh geladen")
        if abs(self.leer_factor - 1) >= 0.03:
            regels.append(f"Netladen leert bij: {self.leer_factor * 100:.0f} % van het berekende verbruik")
        # Morgen: goedkoopste en duurste uur (als de prijzen er al zijn)
        morgen = (d + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        reeks = [(q, self.allin(p)) for q, p in self.prijzen.reeks(morgen, morgen + 86400) if p is not None]
        if len(reeks) >= 48:
            laag, hoog = min(reeks, key=lambda x: x[1]), max(reeks, key=lambda x: x[1])
            regels.append(f"Morgen: goedkoopst om {datetime.fromtimestamp(laag[0]):%H:%M} (€ {_komma(laag[1], 3)}), "
                          f"duurst om {datetime.fromtimestamp(hoog[0]):%H:%M} (€ {_komma(hoog[1], 3)})")
        self.melding("weekrapport", f"🗓️ Je week ({datetime.strptime(maandag, '%Y-%m-%d'):%d/%m}–{d:%d/%m})",
                     "\n".join(regels), wacht_s=3600)

    # ------------------------------------------------------------- automatische back-up
    def backup_bewaren(self):
        map_ = os.path.join(os.environ.get("CAP_SHARE", "/share"), "kwartiermeester")
        os.makedirs(map_, exist_ok=True)
        naam = f"kwartiermeester-backup-{datetime.now():%Y%m%d}.json"
        pad = os.path.join(map_, naam)
        with open(pad + ".tmp", "w", encoding="utf-8") as f:
            json.dump(self.backup(), f, ensure_ascii=False)
        os.replace(pad + ".tmp", pad)
        oud = sorted(x for x in os.listdir(map_) if x.startswith("kwartiermeester-backup-") and x.endswith(".json"))
        for x in oud[:-8]:  # de laatste 8 houden
            try:
                os.remove(os.path.join(map_, x))
            except OSError:
                pass
        self.backup_laatst = {"ts": time.time(), "pad": pad}
        self.gebeurtenis(f"Back-up bewaard: {pad}")
        return pad

    def _auto_backup(self, nu):
        if not self.settings.get("auto_backup", True):
            return
        laatst = (self.backup_laatst or {}).get("ts") or 0
        if nu - laatst < 7 * 86400 or datetime.fromtimestamp(nu).hour < 3:
            return
        if nu - getattr(self, "_backup_poging", 0) < 6 * 3600:
            return
        self._backup_poging = nu
        try:
            self.backup_bewaren()
        except Exception as e:  # noqa: BLE001
            self.gebeurtenis(f"Automatische back-up mislukt: {e}")
            self.melding("problemen", "⚠️ Back-up mislukt", f"De wekelijkse back-up kon niet bewaard worden: {e}",
                         wacht_s=7 * 86400)

    # ------------------------------------------------------------- zelfcontrole
    def zelfcontrole(self):
        s, nu = self.settings, time.time()
        punten, goed = [], []
        velden = {k: v for k, v in s.items() if isinstance(v, str) and v and re.match(r"^(sensor|number|switch|binary_sensor|select)\.", v)
                  and (k.startswith(("entiteit_", "teller_", "lp_entiteit_", "zon_entiteit_")) or k == "prijs_entiteit")}
        for k, v in (self.ent or {}).items():
            if isinstance(v, str) and v and k.startswith("entiteit_"):
                velden.setdefault(k, v)
        try:
            alle = {x["entity_id"]: x for x in self.ha.alle_toestanden()}
        except Exception as e:  # noqa: BLE001
            return {"punten": [f"Home Assistant niet bereikbaar: {e}"], "goed": [], "ts": nu}
        weg, onbeschikbaar = [], []
        for k, ent in sorted(velden.items()):
            st = alle.get(ent)
            if st is None:
                weg.append(ent)
            elif str(st.get("state")).lower() in ("unavailable", "unknown", "none", ""):
                onbeschikbaar.append(ent)
        if weg:
            punten.append("Bestaan niet meer in Home Assistant: " + ", ".join(sorted(set(weg))))
        if onbeschikbaar:
            punten.append("Geven geen waarde (unavailable): " + ", ".join(sorted(set(onbeschikbaar))))
        if not weg and not onbeschikbaar:
            goed.append(f"Alle {len(set(velden.values()))} gekoppelde entiteiten werken.")
        gisteren = (datetime.fromtimestamp(nu) - timedelta(days=1)).strftime("%Y-%m-%d")
        rij = self.db.kosten_dag(gisteren) or {}
        if self.tellers_actief().get("afname"):
            if (rij.get("afname_kwh") or 0) <= 0.05 and (rij.get("injectie_kwh") or 0) <= 0.05:
                punten.append("De energietellers telden gisteren niets: kijk Instellingen → Meters na.")
            else:
                goed.append("De energietellers lopen door.")
        kw = self.db.details(nu - 7 * 86400)
        dekking = len(kw) / (7 * 96)
        if dekking < 0.9:
            punten.append(f"Van de laatste 7 dagen is maar {_komma(dekking * 100, 0)} % van de kwartieren gemeten "
                          "(de add-on stond stil of had geen metingen).")
        else:
            goed.append(f"{_komma(dekking * 100, 0)} % van de kwartieren van de laatste week is gemeten.")
        try:
            g = self.batterij_gezondheid()
            if g.get("rendement") is not None and g["rendement"] < 80:
                punten.append(f"Het rendement van de batterij is maar {_komma(g['rendement'], 1)} % (normaal 85–92 %).")
            if g.get("capaciteit_geschat_kwh") and g.get("capaciteit_kwh"):
                afw = g["capaciteit_geschat_kwh"] / g["capaciteit_kwh"] - 1
                if abs(afw) > 0.15:
                    punten.append(f"De batterij lijkt {_komma(g['capaciteit_geschat_kwh'], 1)} kWh groot, ingesteld is "
                                  f"{_komma(g['capaciteit_kwh'], 1)} kWh. Pas dat aan bij Instellingen → Batterij.")
                else:
                    goed.append("De batterijcapaciteit klopt met wat er gemeten wordt.")
        except Exception:  # noqa: BLE001
            pass
        zi = self.zon_correctie_info()
        if zi and abs(zi["verhouding"] - 1) > 0.3:
            punten.append(f"De zonnevoorspelling zat de laatste {zi['dagen']} dagen {_komma(abs(zi['verhouding'] - 1) * 100, 0)} % "
                          f"{'te hoog' if zi['verhouding'] < 1 else 'te laag'}. Kwartiermeester corrigeert dat, maar kijk "
                          "de instellingen van je panelen in Solcast of Forecast.Solar eens na.")
        if self.za_alarm:
            punten.append(f"Je panelen brengen te weinig op: op zonnige dagen maar {self.za_alarm['pct']} % van normaal.")
        if self.prijzen.fout:
            punten.append(self.prijzen.fout)
        if not self._gsms():
            punten.append("Er is geen gsm gekozen voor meldingen.")
        return {"punten": punten, "goed": goed, "ts": nu}

    def _zelfcontrole_maand(self, nu):
        d = datetime.fromtimestamp(nu)
        maand = d.strftime("%Y-%m")
        if d.day != 1 or d.hour < 10 or self._zelfcontrole_gedaan == maand:
            return
        self._zelfcontrole_gedaan = maand
        r = self.zelfcontrole()
        if r["punten"]:
            self.gebeurtenis(f"Zelfcontrole: {len(r['punten'])} aandachtspunten")
            self.melding("problemen", f"🩺 Zelfcontrole: {len(r['punten'])} aandachtspunt{'en' if len(r['punten']) > 1 else ''}",
                         "\n".join("• " + p for p in r["punten"][:5]), wacht_s=3600)
        else:
            self.gebeurtenis("Zelfcontrole: alles in orde")

    # ------------------------------------------------------------- dashboard voor Home Assistant
    def dashboard_yaml(self):
        s = self.settings
        doel = int(s.get("doel_w") or 5000)
        e = lambda k, d="sensor": f"{d}.kwartiermeester_{k}"
        soc = (self.ent or {}).get("entiteit_batterij_soc") or ""
        regels = [
            "# Kwartiermeester – dashboard voor Home Assistant",
            "# Instellingen → Dashboards → Dashboard toevoegen → Nieuw dashboard → openen →",
            "# ⋮ → Dashboard bewerken → ⋮ → Raw-configuratie-editor → alles vervangen door deze tekst.",
            "title: Kwartiermeester",
            "views:",
            "  - title: Energie",
            "    path: kwartiermeester",
            "    icon: mdi:transmission-tower",
            "    type: sections",
            "    sections:",
            "      - type: grid",
            "        cards:",
            "          - type: heading",
            "            heading: Dit kwartier",
            "          - type: gauge",
            f"            entity: {e('prognose')}",
            "            name: Verwacht kwartiergemiddelde",
            "            min: 0",
            f"            max: {doel + 2000}",
            "            needle: true",
            "            severity:",
            "              green: 0",
            f"              yellow: {int(doel * 0.85)}",
            f"              red: {doel}",
            "          - type: tile",
            f"            entity: {e('maandpiek')}",
            "            name: Maandpiek",
            "          - type: tile",
            f"            entity: {e('net')}",
            "            name: Net nu",
            "          - type: tile",
            f"            entity: {e('prijs')}",
            "            name: Stroomprijs nu",
            "          - type: tile",
            f"            entity: {e('injectieprijs')}",
            "            name: Injectieprijs nu",
            "      - type: grid",
            "        cards:",
            "          - type: heading",
            "            heading: Laden en batterij",
            "          - type: tile",
            f"            entity: {e('lp_modus', 'select')}",
            "            name: Laadmodus",
            "            features_position: bottom",
            "            features:",
            "              - type: select-options",
            "          - type: tile",
            f"            entity: {e('laadpaal')}",
            "            name: Laadpaal",
            "          - type: tile",
            f"            entity: {e('laadvermogen')}",
            "            name: Laadvermogen",
            "          - type: tile",
            f"            entity: {e('batterij')}",
            "            name: Batterij",
        ]
        if soc:
            regels += ["          - type: tile", f"            entity: {soc}", "            name: Batterijniveau"]
        regels += [
            "      - type: grid",
            "        cards:",
            "          - type: heading",
            "            heading: Schakelaars",
            "          - type: tile",
            f"            entity: {e('actief', 'switch')}",
            "            name: Beheer actief",
            "          - type: tile",
            f"            entity: {e('vakantie', 'switch')}",
            "            name: Vakantiemodus",
            "          - type: tile",
            f"            entity: {e('bat_sparen', 'switch')}",
            "            name: Batterij sparen",
            "          - type: tile",
            f"            entity: {e('bat_netladen', 'switch')}",
            "            name: Batterij netladen",
            "          - type: tile",
            f"            entity: {e('besparing_maand')}",
            "            name: Opgeleverd deze maand",
            "      - type: grid",
            "        column_span: 2",
            "        cards:",
            "          - type: history-graph",
            "            title: Laatste 24 uur",
            "            hours_to_show: 24",
            "            entities:",
            f"              - entity: {e('net')}",
            f"              - entity: {e('prognose')}",
            f"              - entity: {e('laadvermogen')}",
            "          - type: history-graph",
            "            title: Stroomprijs",
            "            hours_to_show: 48",
            "            entities:",
            f"              - entity: {e('prijs')}",
        ]
        return "\n".join(regels) + "\n"

    # ------------------------------------------------------------- gas en buitentemperatuur
    def _temp_lezen(self, nu):
        ent = self.settings.get("entiteit_buitentemp")
        if not ent or nu - getattr(self, "_temp_t", 0) < 120:
            return
        self._temp_t = nu
        try:
            st = self.ha.toestand(ent)
            if ent.startswith("weather."):
                w = (st.get("attributes") or {}).get("temperature")
            else:
                w = st.get("state")
            w = float(w)
            self.buiten_temp = w if -40 < w < 50 else None
        except Exception:  # noqa: BLE001
            self.buiten_temp = None

    def _temp_bijhouden(self, k):
        t = getattr(self, "buiten_temp", None)
        if t is None:
            return
        k["temp_som"] = k.get("temp_som", 0.0) + t
        k["temp_n"] = k.get("temp_n", 0) + 1
        k["temp_gem"] = round(k["temp_som"] / k["temp_n"], 2)

    def gas_historiek(self, dagen=60):
        """Eenmalig: gas per dag en de gemiddelde buitentemperatuur per dag uit de geschiedenis van Home Assistant."""
        s = self.settings
        if s.get("gas_historiek_gedaan") or not (s.get("entiteit_gas") or s.get("entiteit_buitentemp")):
            return
        nu = time.time()
        vandaag = datetime.fromtimestamp(nu).replace(hour=0, minute=0, second=0, microsecond=0)
        begin = (vandaag - timedelta(days=dagen)).timestamp()

        def reeks(ent):
            pad = (f"/api/history/period/{quote(_iso(begin - 6 * 3600))}?filter_entity_id={ent}"
                   f"&end_time={quote(_iso(vandaag.timestamp()))}&minimal_response"
                   + ("" if ent.startswith("weather.") else "&no_attributes"))
            data = self.ha._req("GET", pad) or []
            uit = []
            for st in (data[0] if data else []):
                try:
                    w = (st.get("attributes") or {}).get("temperature") if ent.startswith("weather.") else st["state"]
                    uit.append((_tijd(st.get("last_changed") or st.get("last_updated")), float(w)))
                except (KeyError, ValueError, TypeError):
                    continue
            return sorted(uit)
        gas, temp = {}, {}
        if s.get("entiteit_gas"):
            try:
                p = reeks(s["entiteit_gas"])
                for i in range(dagen):
                    d0 = (vandaag - timedelta(days=dagen - i)).timestamp()
                    d1 = d0 + 86400
                    v0 = [v for tt, v in p if tt <= d0]
                    v1 = [v for tt, v in p if tt <= d1]
                    if v0 and v1 and 0 <= v1[-1] - v0[-1] < 60:
                        gas[datetime.fromtimestamp(d0).strftime("%Y-%m-%d")] = round(v1[-1] - v0[-1], 3)
            except Exception as e:  # noqa: BLE001
                log.info("Gasgeschiedenis: %s", e)
        if s.get("entiteit_buitentemp"):
            try:
                p = reeks(s["entiteit_buitentemp"])
                per_dag = {}
                for i, (tt, v) in enumerate(p):  # tijdgewogen gemiddelde per dag
                    volgende = p[i + 1][0] if i + 1 < len(p) else min(tt + 3600, vandaag.timestamp())
                    if -40 < v < 50 and volgende > tt:
                        x = per_dag.setdefault(datetime.fromtimestamp(tt).strftime("%Y-%m-%d"), [0.0, 0.0])
                        duur = min(volgende - tt, 6 * 3600)
                        x[0] += v * duur
                        x[1] += duur
                temp = {d: round(a / b, 2) for d, (a, b) in per_dag.items() if b >= 12 * 3600}
            except Exception as e:  # noqa: BLE001
                log.info("Temperatuurgeschiedenis: %s", e)
        prijs = s.get("gas_prijs", 1.15)
        n = 0
        with self.lock:
            for dag in sorted(set(gas) | set(temp)):
                rij = self.db.kosten_dag(dag) or {}
                gewijzigd = False
                if dag in gas and not rij.get("gas_m3"):
                    rij["gas_m3"], rij["gas_eur"] = gas[dag], gas[dag] * prijs
                    gewijzigd = True
                if dag in temp and rij.get("temp_gem") is None:
                    rij["temp_gem"] = temp[dag]
                    gewijzigd = True
                if gewijzigd:
                    self.db.kosten_opslaan(dag, {k: v for k, v in rij.items() if k != "dag"})
                    n += 1
        s["gas_historiek_gedaan"] = True
        self.settings_bestand.bewaren(s)
        if n:
            self.gebeurtenis(f"Gas en buitentemperatuur aangevuld voor {n} dagen")

    def gas_overzicht(self):
        nu = time.time()
        vandaag = datetime.fromtimestamp(nu).strftime("%Y-%m-%d")
        dagen = [d for d in self.db.kosten_dagen((datetime.fromtimestamp(nu) - timedelta(days=400)).strftime("%Y-%m-%d"))
                 if d["dag"] != vandaag]
        met_gas = [d for d in dagen if d.get("gas_m3") is not None and d.get("gas_m3", 0) >= 0]
        if not any((d.get("gas_m3") or 0) > 0 for d in met_gas):
            return {"leeg": True}
        basis = 16.5  # graaddagen zoals in België gebruikelijk (16,5 °C)
        punten = [{"dag": d["dag"], "m3": round(d["gas_m3"], 2), "temp": d.get("temp_gem"),
                   "gd": None if d.get("temp_gem") is None else round(max(basis - d["temp_gem"], 0), 1)}
                  for d in met_gas[-90:]]
        fit = None
        xy = [(p["gd"], p["m3"]) for p in punten if p["gd"] is not None]
        if len(xy) >= 10:
            n = len(xy)
            mx, my = sum(x for x, _ in xy) / n, sum(y for _, y in xy) / n
            sxx = sum((x - mx) ** 2 for x, _ in xy)
            if sxx > 1:
                b = sum((x - mx) * (y - my) for x, y in xy) / sxx
                a = my - b * mx
                ss_tot = sum((y - my) ** 2 for _, y in xy) or 1
                r2 = 1 - sum((y - (a + b * x)) ** 2 for x, y in xy) / ss_tot
                fit = {"basis_m3": round(max(a, 0), 2), "per_graaddag_m3": round(b, 3), "r2": round(r2, 2), "dagen": n}
        maanden = {}
        for d in met_gas:
            m = maanden.setdefault(d["dag"][:7], {"maand": d["dag"][:7], "m3": 0.0, "eur": 0.0, "gd": 0.0, "dagen_temp": 0, "dagen": 0})
            m["m3"] += d.get("gas_m3") or 0.0
            m["eur"] += d.get("gas_eur") or 0.0
            m["dagen"] += 1
            if d.get("temp_gem") is not None:
                m["gd"] += max(basis - d["temp_gem"], 0)
                m["dagen_temp"] += 1
        lijst = []
        for m in sorted(maanden):
            x = maanden[m]
            verwacht = (fit["basis_m3"] * x["dagen"] + fit["per_graaddag_m3"] * x["gd"]) if fit and x["dagen_temp"] == x["dagen"] else None
            lijst.append({"maand": m, "dagen": x["dagen"], "m3": round(x["m3"], 1), "eur": round(x["eur"], 2),
                          "graaddagen": round(x["gd"]) if x["dagen_temp"] else None,
                          "m3_per_gd": round(x["m3"] / x["gd"], 3) if x["gd"] > 20 else None,
                          "verwacht_m3": None if verwacht is None else round(verwacht, 1)})
        return {"punten": punten, "fit": fit, "maanden": lijst[-13:], "basis_temp": basis,
                "prijs": self.settings.get("gas_prijs"), "temp_nu": getattr(self, "buiten_temp", None),
                "heeft_temp": bool(self.settings.get("entiteit_buitentemp"))}

    # ------------------------------------------------------------- gezinsweergave
    def gezin(self):
        """Eenvoudig: is het nu een goed moment om stroom te gebruiken?"""
        with self.lock:
            nu = time.time()
            s = self.settings
            ber = self.berekenen(nu)
            prijs = self.prijs_nu(nu)
            q0 = (int(nu) // KWARTIER) * KWARTIER
            reeks = [(q, self.allin(e)) for q, e in self.prijzen.reeks(q0, q0 + 24 * 3600) if e is not None]
            prijzen = sorted(p for _, p in reeks)
            laag = prijzen[len(prijzen) // 4] if prijzen else None
            hoog = prijzen[len(prijzen) * 3 // 4] if prijzen else None
            net = self.net_w or 0.0
            overschot = max(-net, 0.0)
            ruimte = max(int(self._ruimte(ber["budget_w"]) // 100 * 100), 0) if self.verbonden() else None
            piek = ber["prognose_w"] > self.doel_w(nu) - s["marge_w"]
            if piek:
                oordeel, titel = "slecht", "Even wachten"
                uitleg = "Het huis verbruikt nu veel. Zet geen grote toestellen aan tot het volgende kwartier."
            elif self.neg_nu:
                oordeel, titel, uitleg = "goed", "Nu gebruiken!", "De stroomprijs is negatief: verbruiken levert geld op."
            elif overschot >= 800:
                oordeel, titel = "goed", "Goed moment"
                uitleg = f"De zon levert {_w(overschot)} meer dan het huis gebruikt."
            elif prijs is not None and laag is not None and prijs <= laag:
                oordeel, titel, uitleg = "goed", "Goed moment", "De stroom is nu goedkoop."
            elif prijs is not None and hoog is not None and prijs >= hoog:
                oordeel, titel, uitleg = "slecht", "Liever later", "De stroom is nu duur."
            else:
                oordeel, titel, uitleg = "matig", "Kan, maar het kan goedkoper", "De prijs zit in het midden van vandaag."
            beste = None
            if len(reeks) >= 8:
                kandidaten = [(sum(p for _, p in reeks[i:i + 8]) / 8, reeks[i][0]) for i in range(0, min(len(reeks), 64) - 7)]
                if kandidaten:
                    p, t0 = min(kandidaten)
                    beste = {"van": t0, "tot": t0 + 7200, "prijs": round(p, 3), "nu": t0 <= q0}
            uren = []
            for i in range(0, min(len(reeks), 48), 4):
                blok = reeks[i:i + 4]
                uren.append({"t": blok[0][0], "prijs": round(sum(p for _, p in blok) / len(blok), 3)})
            wagen = self.voertuig() if hasattr(self, "voertuig") else None
            return {"oordeel": oordeel, "titel": titel, "uitleg": uitleg, "prijs": None if prijs is None else round(prijs, 3),
                    "ruimte_w": None if piek else ruimte, "zon_w": round(self.pv_w) if self.pv_w is not None else None,
                    "overschot_w": round(overschot), "beste": beste, "uren": uren, "laag": laag, "hoog": hoog,
                    "batterij": None if self.soc is None else round(self.soc),
                    "auto": {"naam": wagen.get("naam"), "soc": None if self.auto_soc is None else round(self.auto_soc),
                             "laadt": bool(self.lp_aan) and (self._lp_vermogen_schatting() or 0) > 300} if wagen else None,
                    "vakantie": bool(s.get("vakantie")), "ts": nu}

    def analyse_status(self):
        s = self.settings
        return {"vakantie": bool(s.get("vakantie")), "vakantie_tot": s.get("vakantie_tot") or "",
                "update": self.update_beschikbaar, "zon_correctie": self.zon_correctie_info(),
                "backup_laatst": self.backup_laatst, "profiel": self.huis_profiel_info(),
                "groen": self.groen_info(time.time()),
                "leren": {"factor": round(self.leer_factor, 2), "historiek": self.leer_historiek[-7:]}}
