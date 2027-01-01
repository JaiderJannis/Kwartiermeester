"""
Piekuitleg: wat draaide er tijdens een nieuwe maandpiek, en wat had die piek voorkomen?

Tijdens elk kwartier telt Kwartiermeester mee wat de auto, de batterij, de zon en elk toestel met een meter (of een
schatting) deden. Wordt het kwartier een nieuwe maandpiek, dan gaan die cijfers naar de tabel 'piek'. De uitleg zelf
wordt pas bij het tonen gemaakt. Van pieken van vóór deze functie is er vaak nog een kwartierdetail (auto, batterij,
zon): dan komt de uitleg daaruit, zonder de toestellen apart.

Alle waarden zijn gemiddelden over het kwartier, in W.
"""
import logging
import time
from datetime import datetime

from analyse import KWARTIER, _komma, _w
from nacht import opsomming

log = logging.getLogger("capaciteit")

MINIMUM_W = 2500       # onder deze maandpiek betaal je sowieso het minimum
TOON_W = 50            # kleinere stukken niet apart tonen
MAATREGEL_W = 150      # kleinere stukken zijn de moeite niet om iets aan te doen
LEEG_SOC = 5           # lager ontlaadt de omvormer niet
PER_MAAND = 3          # zoveel pieken per maand tonen (de hoogste)


def _hoofdletter(t):
    return t[:1].upper() + t[1:]


def _airco_naam(n):
    return n if "airco" in n.lower() else f"airco {n}"


def stukken_van(r):
    """Verdeling van het kwartier: (verbruikers, bronnen), elk een lijst van {soort, naam, w, geschat}."""
    auto, laden = r.get("lp"), r.get("bl") or 0.0
    levert, zon = r.get("bo") or 0.0, r.get("z") or 0.0
    totaal = max(r["w"] - (r.get("i") or 0.0) + zon + levert, 0.0)
    auto_w = min(auto or 0.0, totaal)
    laden = min(laden, totaal - auto_w)
    huis = totaal - auto_w - laden
    toestellen = [dict(t) for t in r.get("toestellen") or []]
    # Samen kunnen de toestellen niet meer vragen dan het huis: dan zijn de schattingen te hoog
    gemeten = sum(t["w"] for t in toestellen if not t.get("geschat"))
    geschat = sum(t["w"] for t in toestellen if t.get("geschat"))
    for t, ruimte, som in [(t, max(huis - gemeten, 0.0), geschat) if t.get("geschat") else (t, huis, gemeten) for t in toestellen]:
        if som > ruimte:
            t["w"] *= ruimte / som
    rest = max(huis - sum(t["w"] for t in toestellen), 0.0)
    verbruik = [{"soort": "auto", "naam": "Auto", "w": auto_w}, {"soort": "batterij", "naam": "Batterij laden", "w": laden}]
    verbruik += sorted(toestellen, key=lambda t: -t["w"])
    verbruik.append({"soort": "rest", "naam": "Rest van het huis" if toestellen or auto_w >= TOON_W else "Huis", "w": rest})
    bronnen = [{"soort": "net", "naam": "Net", "w": r["w"]}, {"soort": "batterij", "naam": "Batterij", "w": levert},
               {"soort": "zon", "naam": "Zon", "w": zon}]
    def schoon(l):
        return [{**x, "w": round(x["w"]), "geschat": bool(x.get("geschat"))} for x in l if x["w"] >= TOON_W]
    return schoon(verbruik), schoon(bronnen)


def batterij_toestand(r):
    """(code, tekst) over de batterij: geen | laadde | tegen | leeg | vol_vermogen | hielp."""
    soc, levert = r.get("s1"), r.get("bo") or 0.0
    if soc is None or r.get("bo") is None:
        return "geen", ""
    maxi, op = r.get("ontl_max") or 5000, f"{soc:.0f} %"
    if (r.get("bl") or 0.0) >= MAATREGEL_W:
        return "laadde", f"De batterij ({op}) laadde op dat moment."
    if r.get("blok", 0.0) >= 0.2:
        reden = r.get("blok_reden") or ""
        return "tegen", f"De batterij ({op}) werd tegengehouden" + (f": {reden}." if reden else ".")
    if soc <= max(r.get("min_soc") or 0, LEEG_SOC) + 3:
        return "leeg", f"De batterij was zo goed als leeg ({op})."
    if "blok" not in r and levert < maxi * 0.3:
        return "tegen", f"De batterij had nog {op}, maar leverde bijna niets."
    if levert >= TOON_W:
        return "hielp", f"De batterij ({op}) leverde al {_w(levert)}."
    return "hielp", f"De batterij ({op}) leverde bijna niets."


def maatregelen_van(r, verbruik, over):
    """Wat de netafname in dat kwartier had kunnen verlagen: [{tekst, w}], in volgorde van gemak."""
    uit = []
    def erbij(w, tekst):
        if w >= MAATREGEL_W:
            uit.append({"w": round(w), "tekst": tekst})
    per = {}
    for x in verbruik:
        per.setdefault(x["soort"], []).append(x)
    for x in per.get("auto", []):
        rest = (x["w"] - over) // 100 * 100
        if rest >= (r.get("lp_min") or 1400):
            erbij(x["w"], f"de auto trager laden (hoogstens {_w(rest)} in plaats van {_w(x['w'])})")
        else:
            erbij(x["w"], "het laden van de auto even pauzeren")
    for x in per.get("batterij", []):
        erbij(x["w"], "de batterij op dat moment niet laden")
    code, _ = batterij_toestand(r)
    maxi, cap, soc = r.get("ontl_max") or 5000, r.get("cap") or 0, r.get("s1") or 0
    meer = max(maxi - (r.get("bo") or 0.0), 0.0)
    if code == "tegen" and "auto" not in (r.get("blok_reden") or ""):
        inhoud_w = max(soc - LEEG_SOC, 0) / 100 * cap * 4000  # wat ze een kwartier lang nog kon geven
        erbij(min(meer, inhoud_w), "de batterij laten bijspringen")
    for x in per.get("verbruiker", []) + per.get("taak", []):
        erbij(x["w"], f"{x['naam']} later laten draaien")
    aircos = per.get("airco", [])
    if aircos:
        erbij(sum(x["w"] for x in aircos), (_airco_naam(aircos[0]["naam"]) if len(aircos) == 1 else
                                          f"de airco's ({opsomming([x['naam'] for x in aircos])})") + " even uitzetten")
    for x in per.get("meten", []):
        erbij(x["w"], f"{x['naam']} op een ander moment gebruiken")
    if code == "leeg" and cap and meer >= over:
        kwh = over / 4000
        erbij(meer, f"± {_komma(max(kwh, 0.1), 1)} kWh meer in de batterij overhouden ({max(round(kwh / cap * 100), 1)} %)")
    return uit


def uitleg(r, tarief=0.0):
    """Volledige uitleg bij één piek. r = rij uit 'piek' (of uit het kwartierdetail)."""
    doel, vorig = r["doel"], r.get("vorig") or 0
    grens = max(doel, vorig, MINIMUM_W)   # hieronder was er niets bijgekomen
    over = r["w"] - grens
    uit = {"ts": r["ts"], "w": round(r["w"]), "doel_w": round(doel), "vorig_w": round(vorig), "grens_w": round(grens),
           "boven_doel": r["w"] > doel, "kost_eur": round(over / 1000 * tarief / 12, 2) if tarief and over > 0 else None,
           "verbruik": [], "bronnen": [], "batterij": "", "advies": "", "ook": "", "noot": "", "details": r.get("details", "volledig")}
    if uit["details"] == "geen":
        uit["noot"] = "Van dit kwartier is niet bewaard wat er draaide."
        return uit
    verbruik, bronnen = stukken_van(r)
    uit.update(verbruik=verbruik, bronnen=bronnen, batterij=batterij_toestand(r)[1])
    noten = []
    if r.get("test"):
        noten.append("Testmodus stond aan, dus Kwartiermeester greep niet in.")
    elif r.get("beheer") is False:
        noten.append("Het beheer stond uit, dus Kwartiermeester greep niet in.")
    if uit["details"] == "deels":
        noten.append("Deze piek is van vóór de piekuitleg: je toestellen staan er niet apart bij" +
                     ("." if r.get("lp") is not None else ", en of de auto laadde is niet bewaard."))
    uit["noot"] = " ".join(noten)
    if over <= 0:
        uit["advies"] = f"Dit bleef onder je doel van {_w(doel)}: je hoefde niets te doen."
        return uit
    mogelijk = maatregelen_van(r, verbruik, over)
    genoeg = [m for m in mogelijk if m["w"] >= over]
    onder = f"onder {_w(grens)}" + (" (de piek die er deze maand al stond)" if grens == vorig and vorig > doel else "")
    if genoeg:
        uit["advies"] = f"{_hoofdletter(genoeg[0]['tekst'])} was genoeg om {onder} te blijven."
        if len(genoeg) > 1:
            uit["ook"] = f"Ook genoeg: {' of '.join(m['tekst'] for m in genoeg[1:3])}."
        return uit
    samen, som = [], 0
    for m in sorted(mogelijk, key=lambda m: -m["w"]):
        samen.append(m["tekst"])
        som += m["w"]
        if som >= over:
            uit["advies"] = f"Alleen samen was het genoeg om {onder} te blijven: {opsomming(samen)}."
            return uit
    rest = next((x["w"] for x in verbruik if x["soort"] == "rest"), 0)
    eerst = f"{_hoofdletter(opsomming(samen))} had {_w(som)} gescheeld, maar dat was niet genoeg. " if samen else ""
    if rest >= over - som:
        uit["advies"] = (eerst + f"{_w(rest)} ging naar toestellen zonder eigen meter, zoals een oven, kookplaat of droogkast. "
                         f"{_w(over - som)} minder daarvan was genoeg om {onder} te blijven: zet grote toestellen na elkaar aan.")
    else:
        uit["advies"] = eerst + "Deze piek was moeilijk te vermijden."
    return uit


def toen_draaide(u, aantal=4):
    """'auto 3.700 W, rest van het huis 2.100 W' voor in een melding."""
    l = sorted(u["verbruik"], key=lambda x: -x["w"])[:aantal]
    return ", ".join(f"{x['naam'] if x['soort'] not in ('auto', 'batterij', 'rest') else x['naam'].lower()} "
                     f"{'± ' if x['geschat'] else ''}{_w(x['w'])}" for x in l)


class PiekMixin:
    def _piek_init(self):
        self._pk = None       # lopende telling van dit kwartier (W·s)
        self._pk_foto = None  # wat er bij de vorige meting draaide (geldt tot de volgende meting, net als vorige_afname)
        self._pk_status = (None, None)

    def _piek_herstel(self, st):
        if isinstance(st, dict) and st.get("q") == self.q_start:
            self._pk = st

    # ------------------------------------------------------- meetellen
    def _piek_foto_nemen(self, lp):
        """Wat er nu draait. Mag nooit het tellen van het kwartier zelf storen."""
        try:
            if not self.verbonden():
                return None
            batt = self.batt_w
            toestellen = [{"naam": t["naam"], "w": t["w"], "geschat": bool(t.get("geschat")),
                           "soort": "airco" if t.get("airco") else t["soort"]} for t in self._toestellen_nu()]
            namen = {t["naam"].strip().lower() for t in toestellen}
            for v in self.settings.get("verbruikers") or []:  # schakelaar zonder meter: het ingestelde vermogen
                if not v.get("vermogen_sensor") and (self.vb_toestand.get(v["id"]) or {}).get("aan") \
                        and v["naam"].strip().lower() not in namen:
                    toestellen.append({"naam": v["naam"], "w": v["vermogen_w"], "geschat": True, "soort": "verbruiker"})
            return {"lp": lp, "i": max(-(self.net_w or 0.0), 0.0), "z": self.pv_w,
                    "bl": None if batt is None else max(batt, 0.0), "bo": None if batt is None else max(-batt, 0.0),
                    "blok": self.ontlaad_reden or "onbekend" if self.ontlaad_geblokkeerd else "", "toestellen": toestellen}
        except Exception as e:  # noqa: BLE001
            log.info("Piekuitleg: meten: %s", e)
            return None

    def _piek_tellen(self, foto, sec):
        if not foto or sec <= 0:
            return
        p = self._pk
        if p is None or p["q"] != self.q_start:
            p = self._pk = {"q": self.q_start, "s": 0.0, "som": {}, "blok": {}, "toestellen": {}, "s0": self.soc}
        p["s"] += sec
        for k in ("lp", "i", "z", "bl", "bo"):
            if foto[k] is not None:
                p["som"][k] = p["som"].get(k, 0.0) + foto[k] * sec
        if foto["blok"]:
            p["blok"][foto["blok"]] = p["blok"].get(foto["blok"], 0.0) + sec
        for t in foto["toestellen"]:
            x = p["toestellen"].setdefault(t["naam"], {"ws": 0.0, "soort": t["soort"], "geschat": False})
            x["ws"] += t["w"] * sec
            x["geschat"] = x["geschat"] or t["geschat"]

    # ------------------------------------------------------- bewaren
    def _piek_bewaren(self, gem, vorig):
        """Het net afgesloten kwartier is een nieuwe maandpiek: cijfers bewaren en de uitleg teruggeven (of None)."""
        try:
            s, p = self.settings, self._pk
            rij = {"ts": self.q_start, "w": round(gem, 1), "doel": s["doel_w"], "vorig": vorig}
            if p and p["q"] == self.q_start and p["s"] >= KWARTIER / 2:
                sec = p["s"]
                rij.update({k: round(v / sec, 1) for k, v in p["som"].items()})
                rij["toestellen"] = [{"naam": n, "w": round(x["ws"] / sec, 1), "soort": x["soort"], "geschat": x["geschat"]}
                                     for n, x in p["toestellen"].items() if x["ws"] / sec >= 20]
                rij["blok"] = round(sum(p["blok"].values()) / sec, 2)
                if p["blok"]:
                    rij["blok_reden"] = max(p["blok"], key=p["blok"].get)
                rij.update(s0=p["s0"], s1=self.soc, min_soc=s["bat_min_soc"], cap=s["batterij_capaciteit_kwh"],
                           ontl_max=self.ontlaad_max, lp_min=self.lp_min_w(), beheer=bool(s["actief"]), test=bool(s.get("testmodus")))
            else:
                rij["details"] = "geen"
            self.db.piek_opslaan(self.q_start, rij)
            return uitleg(rij, self._piek_tarief(self.q_start))
        except Exception as e:  # noqa: BLE001
            log.warning("Piekuitleg bewaren mislukt: %s", e)
            return None

    def _piek_tarief(self, ts):
        return self.cap_tarief_voor(datetime.fromtimestamp(ts).strftime("%Y"))

    # ------------------------------------------------------- tonen
    def _piek_rij(self, ts, w, vorig):
        """Bewaarde cijfers van een piek, anders wat er in het kwartierdetail staat."""
        r = self.db.piek(ts)
        if r and r.get("details") != "geen":
            return {**r, "ts": ts, "w": w}
        s = self.settings
        basis = {"ts": ts, "w": w, "doel": (r or {}).get("doel", s["doel_w"]), "vorig": vorig}
        d = next(iter(self.db.details(ts, ts + 1)), None)
        if not d or not any(k in d for k in ("lp", "bo", "z")):
            return {**basis, "details": "geen"}
        rij = {**basis, **{k: d[k] * 4000 for k in ("lp", "i", "bl", "bo", "z") if d.get(k) is not None}}
        if "lp" not in d and not self.lp_gekoppeld():
            rij["lp"] = 0.0
        rij.update(details="deels", s0=d.get("s0"), s1=d.get("s1"), min_soc=s["bat_min_soc"],
                   cap=s["batterij_capaciteit_kwh"], ontl_max=self.ontlaad_max, lp_min=self.lp_min_w())
        return rij

    def piek_overzicht(self, nu=None):
        """Per maand elk kwartier dat een nieuwe maandpiek boven je doel werd, en altijd de maandpiek zelf."""
        nu = nu or time.time()
        doel, maanden = self.settings["doel_w"], {}
        for r in self.db.kwartieren(nu - 396 * 86400):
            if r["gem_w"] <= 0:
                continue
            l = maanden.setdefault(datetime.fromtimestamp(r["ts"]).strftime("%Y-%m"), [])
            vorig = l[-1]["w"] if l else 0
            if r["gem_w"] > vorig:
                l.append({"ts": r["ts"], "w": r["gem_w"], "vorig": vorig})
        uit = []
        for m in sorted(maanden, reverse=True)[:13]:
            l = maanden[m]
            kies = [x for x in l[:-1] if x["w"] > doel][-(PER_MAAND - 1):] + l[-1:]
            uit.append({"maand": m, "pieken": [uitleg(self._piek_rij(x["ts"], x["w"], x["vorig"]), self._piek_tarief(x["ts"]))
                                                 for x in reversed(kies)]})
        return {"doel_w": doel, "maanden": uit}

    def piek_status(self, maandpiek):
        """Korte uitleg bij de maandpiek van nu, voor op het Overzicht."""
        if not maandpiek or maandpiek.get("lopend") or maandpiek["piek_w"] <= max(self.settings["doel_w"], MINIMUM_W):
            return None
        sleutel = (maandpiek["ts"], maandpiek["piek_w"], self.settings["doel_w"])
        if self._pk_status[0] != sleutel:
            rijen = self.db.kwartieren(datetime.fromtimestamp(maandpiek["ts"]).replace(
                day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
            vorig = max((r["gem_w"] for r in rijen if r["ts"] < maandpiek["ts"]), default=0)
            u = uitleg(self._piek_rij(maandpiek["ts"], maandpiek["piek_w"], vorig))
            self._pk_status = (sleutel, {"toen": toen_draaide(u, 3), "advies": u["advies"], "noot": u["noot"]})
        return self._pk_status[1]
