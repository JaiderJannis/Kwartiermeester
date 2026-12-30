"""
Waakhond voor de metingen: merkt het als een sensor stilvalt en legt uit wat je kan doen.

Drie manieren waarop een meting stilvalt:
  weg    de entiteit bestaat niet meer in Home Assistant (hernoemd of verwijderd)
  leeg   de entiteit bestaat, maar geeft geen waarde (unavailable / unknown)
  vast   er komt nog een waarde, maar ze beweegt niet meer terwijl dat wel zou moeten

Bij 'vast' is voorzichtigheid nodig: 0 W, een geparkeerde wagen of een volle batterij staan terecht stil.
Daarom telt het alleen als iets anders het tegenspreekt (er ging energie door, of een vermogen ≠ 0 W staat
al heel lang op exact hetzelfde getal).
"""
import logging
import time
from datetime import datetime

log = logging.getLogger("capaciteit")

LEEG = ("unavailable", "unknown", "none", "")
CONTROLE_S = 60
MIN, UUR = 60, 3600

# groep → icoon, naam, zo lang mag een sensor zonder waarde zitten voor we waarschuwen, waarschuwen op gsm?
GROEPEN = {
    "net": ("⚡", "Netmeter", 15 * MIN, True),
    "batterij": ("🔋", "Batterij", 15 * MIN, True),
    "laadpaal": ("🚗", "Laadpaal", 15 * MIN, True),
    "zon": ("☀️", "Zonnepanelen", 30 * MIN, True),
    "wagen": ("🚙", "Wagen", 6 * UUR, True),        # wagens slapen: hun cloud geeft soms uren niets
    "voorspelling": ("🌤️", "Zonnevoorspelling", 6 * UUR, True),
    "tellers": ("🔢", "Energietellers", 3 * UUR, True),
    "gas": ("🔥", "Gasmeter", 6 * UUR, True),
    "weer": ("🌡️", "Buitentemperatuur", 6 * UUR, True),
    # Een slimme stekker trek je zelf al eens uit: wel tonen bij de controle, geen melding
    "toestel": ("🔌", "Toestellen", 24 * UUR, False),
}
HERLADEN = ("Herlaad de integratie in Home Assistant: Instellingen → Apparaten en diensten → {integratie} → ⋮ → Herladen. "
            "Helpt dat niet, herstart dan Home Assistant.")


def _tijdstip(tekst):
    try:
        return datetime.fromisoformat(str(tekst).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def duur_tekst(s):
    m = int(s // 60)
    if m < 60:
        return f"{m} min"
    if m < 48 * 60:
        return f"{m // 60} u" + (f" {m % 60} min" if m % 60 and m < 600 else "")
    return f"{m // 1440} dagen"


class WaakhondMixin:
    def _waak_init(self):
        self.waak = {}            # entiteit → {"soort", "sinds", "gemeld", "genegeerd", "goed"}
        self._waak_t = 0.0        # laatste controle
        self._waak_vers = True    # na een start of onderbreking: tijden opnieuw laten beginnen
        self._waak_meet_t = None
        self._waak_energie = {}   # naam → {"waarde", "kwh", "sinds"}: energie sinds de waarde laatst veranderde
        self._waak_lp_raar = None

    def _waak_state(self):
        return {e: {k: w.get(k) for k in ("soort", "sinds", "gemeld", "genegeerd", "waarde")}
                for e, w in self.waak.items() if w.get("gemeld") or w.get("genegeerd")}

    def _waak_herstel(self, st):
        for e, w in (st if isinstance(st, dict) else {}).items():
            if isinstance(w, dict) and w.get("soort") in ("weg", "leeg", "vast") and isinstance(w.get("sinds"), (int, float)):
                self.waak[e] = {**w, "goed": 0}

    # ------------------------------------------------------------- wat houden we in de gaten?
    def _waak_lijst(self):
        """[{entiteit, groep, naam, rol, waar}] – elke entiteit één keer, de belangrijkste rol eerst."""
        s, e, uit = self.settings, self.ent, []
        uit += [{"entiteit": e.get("entiteit_net"), "groep": "net", "naam": "netmeter", "rol": "net", "waar": "add-on"},
                {"entiteit": s.get("entiteit_net_afname"), "groep": "net", "naam": "afname van het net", "rol": "net_hoofd", "waar": "Meters"},
                {"entiteit": s.get("entiteit_net_injectie"), "groep": "net", "naam": "injectie op het net", "rol": "net_hoofd", "waar": "Meters"},
                {"entiteit": e.get("entiteit_batterij"), "groep": "batterij", "naam": "vermogen van de batterij", "rol": "batt_w", "waar": "add-on"},
                {"entiteit": e.get("entiteit_batterij_soc"), "groep": "batterij", "naam": "batterij-%", "rol": "batt_soc", "waar": "add-on"},
                {"entiteit": e.get("entiteit_batterij_max_laden"), "groep": "batterij", "naam": "max. laadvermogen", "rol": "batt_stuur", "waar": "add-on"},
                {"entiteit": e.get("entiteit_batterij_max_ontladen"), "groep": "batterij", "naam": "max. ontlaadvermogen", "rol": "batt_stuur", "waar": "add-on"},
                {"entiteit": s.get("lp_entiteit_verbonden"), "groep": "laadpaal", "naam": "auto verbonden", "rol": "lp_status", "waar": "Laadpaal"},
                {"entiteit": s.get("lp_entiteit_vermogen"), "groep": "laadpaal", "naam": "laadvermogen", "rol": "lp_w", "waar": "Laadpaal"},
                {"entiteit": s.get("lp_entiteit_stroom"), "groep": "laadpaal", "naam": "laadstroom", "rol": "lp_stuur", "waar": "Laadpaal"},
                {"entiteit": s.get("lp_entiteit_schakelaar"), "groep": "laadpaal", "naam": "laden aan/uit", "rol": "lp_stuur", "waar": "Laadpaal"},
                {"entiteit": s.get("entiteit_pv"), "groep": "zon", "naam": "vermogen van de zonnepanelen", "rol": "pv", "waar": "Meters"}]
        for w in s.get("voertuigen") or []:
            uit += [{"entiteit": w.get("soc_entiteit"), "groep": "wagen", "naam": f"batterij-% van {w['naam']}", "rol": "auto_soc",
                     "waar": "Wagens", "wagen": w["id"]},
                    {"entiteit": w.get("verbonden_entiteit"), "groep": "wagen", "naam": f"kabel van {w['naam']}", "rol": "auto_kabel",
                     "waar": "Wagens", "wagen": w["id"]}]
        uit += [{"entiteit": s.get("zon_entiteit_vandaag_rest"), "groep": "voorspelling", "naam": "zon rest van vandaag", "rol": "voorspelling", "waar": "Batterij"},
                {"entiteit": s.get("zon_entiteit_morgen"), "groep": "voorspelling", "naam": "zon morgen", "rol": "voorspelling", "waar": "Batterij"}]
        uit += [{"entiteit": ent, "groep": "tellers", "naam": naam, "rol": "teller_" + k, "waar": "Meters"} for k, ent, naam in (
            ("afname", s.get("teller_afname"), "teller afname"), ("injectie", s.get("teller_injectie"), "teller injectie"),
            ("zon", s.get("teller_zon"), "teller zon"), ("batt_laad", s.get("teller_batt_laad"), "teller batterij laden"),
            ("batt_ontlaad", s.get("teller_batt_ontlaad"), "teller batterij ontladen"))]
        uit += [{"entiteit": s.get("entiteit_gas"), "groep": "gas", "naam": "gasmeter", "rol": "gas", "waar": "Meters"},
                {"entiteit": s.get("entiteit_buitentemp"), "groep": "weer", "naam": "buitentemperatuur", "rol": "weer", "waar": "Meters"}]
        for t in s.get("taken") or []:
            uit.append({"entiteit": t.get("vermogen_sensor"), "groep": "toestel", "naam": t["naam"], "rol": "toestel", "waar": "Verbruikers"})
        for m in s.get("meetpunten") or []:
            uit.append({"entiteit": m.get("sensor") or m.get("aan_entiteit"), "groep": "toestel", "naam": m["naam"], "rol": "toestel", "waar": "Verbruikers"})
        for v in s.get("verbruikers") or []:
            for ent in (v.get("schakelaar"), v.get("vermogen_sensor")):
                uit.append({"entiteit": ent, "groep": "toestel", "naam": v["naam"], "rol": "toestel", "waar": "Verbruikers"})
        gezien, lijst = set(), []
        for x in uit:
            if x["entiteit"] and x["entiteit"] not in gezien:
                gezien.add(x["entiteit"])
                lijst.append(x)
        return lijst

    # ------------------------------------------------------------- energie die ergens door ging (elke stap)
    def _waak_meten(self, nu):
        """Telt hoeveel energie er door batterij, auto en meters ging sinds hun sensor laatst veranderde."""
        dt = nu - self._waak_meet_t if self._waak_meet_t else 0
        self._waak_meet_t = nu
        if not 0 < dt <= 60 or not self.verbonden():
            return
        h = dt / 3600 / 1000
        def tel(naam, waarde, kw_h):
            r = self._waak_energie.get(naam)
            if waarde is None:
                self._waak_energie.pop(naam, None)
            elif not r or r["waarde"] != waarde:
                self._waak_energie[naam] = {"waarde": waarde, "kwh": 0.0, "sinds": nu}
            else:
                r["kwh"] += kw_h
        # Tijdens een Huawei-batterijcontrole kan het % terecht vreemd doen
        tel("batt_soc", None if self.batt_w is None or self.bat_kalibratie == "bezig" else self.soc, (self.batt_w or 0) * h)
        wagen = self.voertuig()
        laadt = self.lp_w is not None and self.lp_verbonden is not False
        tel("auto_soc", (wagen["id"], self.auto_soc) if wagen and laadt and self.auto_soc is not None else None, (self.lp_w or 0) * h)
        # Een laadpaal kan niet meer leveren dan er in huis binnenkomt; en zonder auto niets
        onmogelijk = False
        if self.lp_w is not None and self.net_w is not None and self.pv_w is not None:
            totaal = max(self.pv_w + self.net_w - (self.batt_w or 0.0), 0.0)
            onmogelijk = self.lp_w > totaal + 500 and (not self.ent.get("entiteit_batterij") or self.batt_w is not None)
        self._waak_lp_raar = (self._waak_lp_raar or nu) if onmogelijk else None
        # Energietellers: de verwachte energie loopt op tot de teller zelf beweegt (_waak_oordeel zet ze terug)
        net, batt = self.net_w or 0.0, self.batt_w or 0.0
        for k, w in (("afname", net), ("injectie", -net), ("zon", self.pv_w or 0.0), ("batt_laad", batt), ("batt_ontlaad", -batt)):
            r = self._waak_energie.get("teller_" + k)
            if r:
                r["kwh"] += max(w, 0.0) * h

    def _waak_vast(self, x, st, waarde, nu):
        """Beweegt een sensor niet meer terwijl dat wel zou moeten? Geeft het tijdstip van stilvallen, of None."""
        rol = x["rol"]
        if rol in ("net", "net_hoofd", "batt_w", "pv", "lp_w"):
            attr = st.get("attributes") or {}
            kw = attr.get("unit_of_measurement") == "kW"
            if abs(waarde * (1000 if kw else 1)) > 50:
                gemeld = _tijdstip(st.get("last_reported") or st.get("last_updated"))
                veranderd = _tijdstip(st.get("last_changed"))
                if gemeld and nu - gemeld > (60 if rol == "lp_w" else 30) * MIN:
                    return gemeld
                # Exact hetzelfde vermogen, al een uur lang: een echte meting schommelt altijd een beetje. Niet voor de
                # laadpaal (die rekent soms met de ingestelde stroom) en niet voor grove sensoren (bv. "0.4" kW).
                fijn = not kw or len(str(st.get("state")).partition(".")[2]) >= 3
                if rol != "lp_w" and fijn and veranderd and nu - veranderd > 60 * MIN:
                    return veranderd
            if rol == "lp_w" and self._waak_lp_raar and nu - self._waak_lp_raar > 15 * MIN:
                return self._waak_lp_raar
            return None
        r = self._waak_energie.get(rol)
        if rol == "batt_soc" and r:
            cap = self.settings.get("batterij_capaciteit_kwh") or 10.0
            return r["sinds"] if abs(r["kwh"]) > max(cap * 0.15, 1.0) else None
        if rol == "auto_soc" and r and r["waarde"][0] == x["wagen"] and waarde < 98:
            cap = next((w["capaciteit_kwh"] for w in self.settings.get("voertuigen") or [] if w["id"] == x["wagen"]), 60.0)
            return r["sinds"] if r["kwh"] > cap * 0.2 else None
        if rol.startswith("teller_"):
            if not r or r["waarde"] != waarde:
                self._waak_energie[rol] = {"waarde": waarde, "kwh": 0.0, "sinds": nu}
            elif r["kwh"] > 5 and nu - r["sinds"] > 6 * UUR:
                return r["sinds"]
        return None

    def _waak_oordeel(self, x, nu):
        """(soort, sinds, toestand); soort is None als de sensor werkt. RuntimeError/URLError = Home Assistant zelf."""
        try:
            st = self.ha.toestand(x["entiteit"])
        except RuntimeError as e:
            if "HTTP 404" in str(e):
                return "weg", nu, None
            raise
        toestand = str((st or {}).get("state")).strip().lower()
        if toestand == "unknown" and x["rol"].endswith("_stuur"):
            return None, nu, toestand  # sommige knoppen hebben nooit een waarde, maar werken wel
        if toestand in LEEG:
            if x["rol"] == "pv" and not self._waak_zon_op(nu):
                return None, nu, None  # sommige omvormers slapen 's nachts
            return "leeg", nu, None
        try:
            waarde = float(toestand)
        except ValueError:
            return None, nu, toestand
        sinds = self._waak_vast(x, st, waarde, nu)
        return ("vast", sinds, toestand) if sinds else (None, nu, toestand)

    def _waak_zon_op(self, nu):
        try:
            return str(self.ha.toestand("sun.sun")["state"]) == "above_horizon"
        except Exception:  # noqa: BLE001
            return 10 <= datetime.fromtimestamp(nu).hour < 16

    # ------------------------------------------------------------- elke minuut
    def _waak_controle(self, nu):
        self._waak_meten(nu)
        if nu - self._waak_t < CONTROLE_S:
            return
        if nu - self._waak_t > 5 * CONTROLE_S:
            self._waak_vers = True
        self._waak_t = nu
        lijst = self._waak_lijst()
        try:
            oordelen = [(x, self._waak_oordeel(x, nu)) for x in lijst]
        except Exception as e:  # noqa: BLE001 – Home Assistant zelf is weg: dat is geen fout van één sensor
            self._waak_vers = True
            log.info("Metingen nakijken: %s", e)
            return
        if self._waak_vers:
            # Net gestart, of Home Assistant was weg: integraties krijgen opnieuw de tijd om op te starten
            self._waak_vers = False
            self.waak = {e: w for e, w in self.waak.items() if w.get("gemeld") or w.get("genegeerd")}
        nog = {x["entiteit"] for x in lijst}
        self.waak = {e: w for e, w in self.waak.items() if e in nog}  # niet meer gekozen: vergeten
        hersteld = []
        for x, (soort, sinds, toestand) in oordelen:
            w = self.waak.get(x["entiteit"])
            if soort is None:
                if w and w["soort"] == "vast" and toestand in (None, w.get("waarde")):
                    # Na een herstart of het uittrekken van de kabel is er geen bewijs meer dat hij vastzit, maar hij
                    # bewoog ook nog niet: pas goed als er een andere waarde komt.
                    w["goed"] = 0
                elif w:
                    w["goed"] = w.get("goed", 0) + 1
                    if w["goed"] >= 2:  # twee keer na elkaar goed, anders blijft een haperende sensor pendelen
                        del self.waak[x["entiteit"]]
                        if w.get("gemeld") and not w.get("genegeerd"):
                            hersteld.append(x)
                continue
            if not w:
                w = self.waak[x["entiteit"]] = {"soort": soort, "sinds": sinds, "gemeld": False, "genegeerd": False}
            w.update(soort=soort, goed=0, waarde=toestand)
        self._waak_melden(nu, hersteld)

    def _waak_actief(self, nu, lijst=None):
        """Sensoren die lang genoeg stilliggen om iets over te zeggen."""
        uit = []
        for x in lijst if lijst is not None else self._waak_lijst():
            w = self.waak.get(x["entiteit"])
            if w and (w["soort"] == "vast" or w.get("gemeld") or nu - w["sinds"] >= GROEPEN[x["groep"]][2]):
                uit.append({**x, **{k: w.get(k) for k in ("soort", "sinds", "gemeld", "genegeerd")}})
        return uit

    def _waak_melden(self, nu, hersteld):
        nieuw = [x for x in self._waak_actief(nu) if not x["gemeld"] and not x["genegeerd"]]
        for x in nieuw:
            self.waak[x["entiteit"]]["gemeld"] = True
            self.gebeurtenis(f"Meting stilgevallen: {x['naam']} ({x['entiteit']}) {self._waak_wat(x, nu)}")
        # Valt de netmeting helemaal weg of schakelt hij over op de reserve, dan bestaat daar al een eigen melding voor
        push = [x for x in nieuw if GROEPEN[x["groep"]][3]
                and not (x["groep"] == "net" and (not self.verbonden() or (x["rol"] == "net_hoofd" and self.net_bron == "reserve")))]
        if push:
            groepen = list(dict.fromkeys(x["groep"] for x in push))
            namen = [GROEPEN[g][1] for g in groepen]
            titel = f"⚠️ {namen[0]}: meting valt stil" if len(namen) == 1 else "⚠️ Metingen vallen stil: " + ", ".join(n.lower() for n in namen)
            regels = [f"• {x['naam'][0].upper() + x['naam'][1:]} {self._waak_wat(x, nu)}." for x in push[:5]]
            if len(push) > 5:
                regels.append(f"• en nog {len(push) - 5} andere.")
            if len(groepen) == 1:
                regels.append(self._waak_gevolg(groepen[0], push))
                regels.append("Wat je kan doen: " + self._waak_stappen(groepen[0], push)[0])
            regels.append("Alle stappen staan op het overzicht van Kwartiermeester.")
            self.melding("problemen", titel, "\n".join(regels), wacht_s=6 * UUR, dringend="net" in groepen)
        if hersteld:
            for x in hersteld:
                self.gebeurtenis(f"Meting werkt weer: {x['naam']} ({x['entiteit']})")
            terug = [x for x in hersteld if GROEPEN[x["groep"]][3]]
            if terug:
                self.melding("problemen", "✅ " + ", ".join(dict.fromkeys(GROEPEN[x["groep"]][1] for x in terug)) + ": meting werkt weer",
                             (lambda n: n[0].upper() + n[1:])(", ".join(x["naam"] for x in terug[:5]))
                             + (" en andere" if len(terug) > 5 else "") + ". Je hoeft niets meer te doen.", wacht_s=UUR)

    # ------------------------------------------------------------- uitleg
    def _waak_wat(self, x, nu):
        if x["soort"] == "weg":
            return "bestaat niet meer in Home Assistant"
        duur = duur_tekst(max(nu - x["sinds"], 60))
        if x["soort"] == "leeg":
            return f"geeft al {duur} geen waarde"
        if x["rol"] == "lp_w" and self._waak_lp_raar:
            return f"geeft al {duur} meer dan je hele huis verbruikt"
        return f"staat al {duur} op dezelfde waarde" + (", terwijl de batterij wel werkt" if x["rol"] == "batt_soc" else
                                                       ", terwijl de laadpaal wel laadt" if x["rol"] == "auto_soc" else
                                                       ", terwijl er wel stroom gebruikt wordt" if x["groep"] == "tellers" else "")

    def _waak_gevolg(self, groep, xs):
        rollen = {x["rol"] for x in xs}
        if groep == "net":
            if self.net_bron == "reserve":
                return "Kwartiermeester gebruikt zolang je andere netmeter."
            if "net_hoofd" not in rollen and self.settings.get("entiteit_net_afname"):
                return "Je hoofdmeting werkt nog. Alleen de reserve valt weg."
            return "Kwartiermeester ziet niet wat je van het net neemt. De piekbewaking werkt dan niet."
        if groep == "batterij":
            if "batt_soc" in rollen:
                vast = all(x["soort"] == "vast" for x in xs if x["rol"] == "batt_soc")
                return ("Kwartiermeester rekent met een verkeerd batterij-%, dus netladen en sparen kunnen fout lopen." if vast else
                        "Zonder batterij-% laadt Kwartiermeester de batterij niet van het net.")
            if "batt_w" in rollen:
                return "Kwartiermeester weet niet of de batterij laadt of ontlaadt. Het overzicht en de kosten kloppen zolang niet."
            return "Kwartiermeester kan het laden of ontladen van de batterij zolang niet begrenzen."
        if groep == "laadpaal":
            if any(x["rol"] == "lp_status" and x["soort"] == "leeg" for x in xs):
                return "Kwartiermeester denkt zolang dat er geen auto hangt, en laadt dus niet."
            if "lp_stuur" in rollen:
                return "Kwartiermeester kan de laadpaal zolang niet sturen."
            if "lp_status" in rollen:
                return "Kwartiermeester weet niet of er een auto aan de laadpaal hangt."
            return "Het laadvermogen klopt niet, dus ook de laadsessies en de kosten van de auto niet."
        if groep == "zon":
            return "Je zonnestroom telt zolang niet juist mee in het overzicht en de kosten. De piekbewaking werkt gewoon."
        if groep == "wagen":
            if "auto_soc" not in rollen:
                return "Kwartiermeester herkent deze wagen zolang niet vanzelf aan de laadpaal."
            return "Laden tot een bepaald % en het vertrekschema werken zolang niet juist voor deze wagen."
        return {"voorspelling": "Kwartiermeester weet niet hoeveel zon er komt, en kan de batterij te veel of te weinig van het net laden.",
                "tellers": "Je verbruik en kosten zijn zolang minder nauwkeurig.",
                "gas": "Je gasverbruik wordt zolang niet bijgehouden.",
                "weer": "Kwartiermeester voorspelt je verbruik zolang zonder de temperatuur.",
                "toestel": "Het verbruik van dit toestel wordt zolang niet getoond."}[groep]

    def _waak_stappen(self, groep, xs):
        stappen, rest = [], [x for x in xs if x["soort"] != "weg"]
        weg = [x for x in xs if x["soort"] == "weg"]
        zelf = [x for x in weg if x["waar"] == "add-on"]
        kiezen = [x for x in weg if x["waar"] != "add-on"]
        if zelf:
            stappen.append("Herstart de add-on Kwartiermeester: dan zoekt hij zelf de nieuwe naam van de sensor. Vulde je de sensor zelf in "
                           "bij de configuratie van de add-on, pas hem dan daar aan.")
        if kiezen:
            stappen.append("Kies de sensor opnieuw bij " + " en ".join(dict.fromkeys(f"Instellingen → {x['waar']}" for x in kiezen))
                           + ". Meestal kreeg hij een andere naam na een update van de integratie.")
        if not rest:
            return stappen
        lokaal = any(x["entiteit"].split(".", 1)[-1].startswith("huawei_lokaal_") for x in rest)
        if lokaal:
            stappen += ["Kijk in de FusionSolar-app of je omvormer online is.",
                        "Kijk bij Instellingen → Controle wat er staat bij \"Huawei rechtstreeks\", en herstart daarna de add-on Kwartiermeester."]
        elif groep == "net":
            stappen += ["Kijk of je netmeter stroom en wifi heeft, bv. via zijn eigen app.", HERLADEN.format(integratie="je netmeter")]
        elif groep in ("batterij", "zon"):
            stappen += ["Kijk in de app van je omvormer (bv. FusionSolar) of de omvormer" + (" en de batterij" if groep == "batterij" else "")
                        + " online " + ("zijn." if groep == "batterij" else "is."),
                        HERLADEN.format(integratie="je omvormer (bv. Huawei Solar)")]
        elif groep == "laadpaal" and any("alfen_lokaal_" in str(x.get("entiteit")) for x in xs):
            stappen += ["Kijk of de laadpaal stroom en netwerk heeft, en of zijn IP-adres nog klopt met dat in de add-on-opties.",
                        "Kijk in de laadpaal of Active Load Balancing nog aan staat, met databron Energiebeheersysteem.",
                        "Blijft het zo, dan kan je bij Laadpaal → Koppeling terug naar de vorige koppeling."]
        elif groep == "laadpaal":
            stappen += ["Sluit de app van je laadpaal op je gsm. Een Alfen laat maar één aanmelding tegelijk toe, dus de app kan Home Assistant buitensluiten.",
                        "Kijk of de laadpaal stroom en netwerk heeft.",
                        HERLADEN.format(integratie="je laadpaal (bv. Alfen Wallbox)")]
        elif groep == "wagen":
            if any(x["soort"] == "vast" for x in rest):
                stappen.append("Kijk bij Laadpaal → Mijn wagens of de juiste wagen gekozen is: misschien hangt je andere wagen aan de laadpaal.")
            stappen += ["Open de app van de wagen. Zie je daar ook geen nieuw %, dan ligt het aan de wagen of aan het merk, en komt het meestal vanzelf terug.",
                        "Werkt de app wel, meld je dan in Home Assistant opnieuw aan bij de integratie van je wagen, zeker als je wachtwoord veranderd is."]
        elif groep == "voorspelling":
            stappen += [HERLADEN.format(integratie="Solcast of Forecast.Solar"),
                        "Bij Solcast kan ook je daglimiet op zijn. Dan komt het de volgende dag vanzelf terug."]
        elif groep == "tellers":
            stappen += ["Kijk in Home Assistant of deze teller nog oploopt.", "Kies anders een andere teller bij Instellingen → Meters."]
        elif groep == "toestel":
            stappen.append("Kijk of de slimme stekker of het toestel stroom en wifi heeft.")
        else:
            stappen.append(HERLADEN.format(integratie="de integratie van deze sensor"))
        return stappen

    def waak_status(self, nu):
        """Voor het dashboard: per groep wat er stilligt, wat dat betekent en wat je kan doen."""
        lijst = self._waak_lijst()
        actief = self._waak_actief(nu, lijst)
        groepen = []
        for g in GROEPEN:
            for genegeerd in (False, True):
                xs = [x for x in actief if x["groep"] == g and bool(x["genegeerd"]) == genegeerd]
                if xs:
                    groepen.append({"groep": g, "icoon": GROEPEN[g][0], "naam": GROEPEN[g][1], "belangrijk": GROEPEN[g][3],
                                    "genegeerd": genegeerd, "gevolg": self._waak_gevolg(g, xs), "stappen": self._waak_stappen(g, xs),
                                    "sensoren": [{"entiteit": x["entiteit"], "naam": x["naam"], "wat": self._waak_wat(x, nu)} for x in xs]})
        return {"totaal": len(lijst), "gecontroleerd": self._waak_t > 0, "groepen": groepen}

    def waak_controle_regel(self, nu):
        """Eén regel voor de installatiecontrole."""
        st = self.waak_status(nu)
        fout = [g for g in st["groepen"] if not g["genegeerd"]]
        if fout:
            info = "; ".join(f"{x['naam']} {x['wat']} ({x['entiteit']})" for g in fout for x in g["sensoren"])
        else:
            info = f"{st['totaal']} sensoren worden elke minuut nagekeken" if st["totaal"] else "nog geen sensoren gekozen"
            stil = sum(len(g["sensoren"]) for g in st["groepen"])
            if stil:
                info += f" · {stil} genegeerd tot ze weer werken"
        return {"naam": "Metingen lopen door", "ok": not fout, "info": info}

    def waak_negeren(self, entiteiten, aan=True):
        with self.lock:
            for e in entiteiten:
                if e in self.waak:
                    self.waak[e]["genegeerd"] = bool(aan)
                    self.gebeurtenis(f"Via dashboard: waarschuwing over {e} " + ("genegeerd tot hij weer werkt" if aan else "weer aan"))
            self._bewaar_state()
            return self.waak_status(time.time())
