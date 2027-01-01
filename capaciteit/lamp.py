"""
Netlamp: een of meer kleurenlampen tonen hoeveel stroom je van het net haalt.

Overgenomen uit de Node-RED-flow "RGB Netverbruik indicator": zelfde kleuren, grenzen, helderheid per uur en
nachtpauze, en ook hier gaat er enkel een opdracht naar de lamp als de kleur of de helderheid verandert. Zet je de
lamp zelf uit, dan blijft ze dus uit tot de volgende verandering.

Anders dan in de flow:
  * rood op volle sterkte zolang de kwartierpiek dreigt, en (als je dat wil) groen bij goedkope stroom;
  * groen pas als je een halve minuut teruglevert: valt een groot toestel uit, dan levert de batterij nog even door;
  * de lamp verkleurt vloeiend;
  * geel is oranjer: zuiver geel lijkt op veel ledlampen groen;
  * we kijken na of de lamp de kleur echt toont. In de flow bleef ze na een gemiste opdracht op de oude kleur staan.
"""
import colorsys
import logging
import threading
import time
from datetime import datetime

log = logging.getLogger("capaciteit")

NUL_BAND_W = 30        # zo dicht bij 0 W is het "niets van of naar het net"
STABIEL_S = 4          # zo lang moet een nieuwe kleur aanhouden voor de lamp verandert
GROEN_NA_S = 30        # zo lang terugleveren voor de lamp groen wordt; tot dan wit
NAKIJKEN_S = 30        # zo lang na een opdracht (en daarna telkens) de kleur van de lamp nakijken
BEREIKBAAR_S = 10      # zo vaak kijken of de lampen bereikbaar zijn
MAX_HERSTEL = 3        # zo vaak na elkaar verbeteren; daarna stuurt blijkbaar iets anders de lamp ook
STAP_S = 0.3           # tussen twee tussenkleuren, voor lampen die zelf niet vloeiend kunnen verkleuren
KAN_OVERGANG = 32      # Home Assistant: LightEntityFeature.TRANSITION
PAUZE_UUR = 4          # tussen 4 en 5 uur geen opdrachten: Home Assistant ruimt dan zijn database op
OPNIEUW_S = 60         # na een mislukte opdracht
KLEUREN = {
    "wit": (255, 255, 255),
    "groen": (0, 255, 0),
    "blauw": (0, 0, 255),
    "geel": (255, 170, 0),
    "rood": (255, 0, 0),
}


def kleur_klopt(toestand, rgb):
    """Toont deze lamp de gevraagde kleur? Uit, onbereikbaar of zonder kleurinfo telt als goed: dan blijven we eraf."""
    a = toestand.get("attributes") or {}
    if toestand.get("state") != "on" or a.get("color_mode") in (None, "onoff", "brightness", "unknown"):
        return True
    echt = a.get("rgb_color")
    if not echt or len(echt) != 3:
        return True
    h1, s1, _ = colorsys.rgb_to_hsv(*(x / 255 for x in rgb))
    h2, s2, _ = colorsys.rgb_to_hsv(*(x / 255 for x in echt))
    if s1 == 0:
        return s2 < 0.5
    verschil = abs(h1 - h2)
    return s2 >= 0.4 and min(verschil, 1 - verschil) <= 25 / 360


class LampMixin:
    def _lamp_init(self):
        # gestuurd = wat de lampen het laatst aanvaardden: {"lampen", "rgb", "pct"}; blijft bewaard over een herstart,
        # zodat een update een lamp die je zelf uitzette niet weer aansteekt
        self.lamp_gestuurd = {}
        self.lamp_kleur = None
        self.lamp_reden = ""
        self.lamp_fout = ""
        self._lamp_kandidaat = None
        self._lamp_sinds = 0.0
        self._lamp_piek = False
        self._lamp_bezig = False
        self._lamp_wacht_tot = 0.0
        self._lamp_terug_sinds = None
        self._lamp_nagekeken = 0.0
        self._lamp_gekeken = 0.0
        self.lamp_uit = []        # lampen die uit staan (zelf uitgezet)
        self.lamp_weg = []        # lampen die Home Assistant niet kan bereiken (bv. een ESPHome-lamp zonder wifi)
        self._lamp_herstel_n = 0
        self.lamp_strijd = False  # iets anders (bv. Node-RED) zet de lamp telkens weer anders

    def _lamp_herstel(self, st):
        self.lamp_gestuurd = st if isinstance(st, dict) else {}

    # ------------------------------------------------------- welke kleur?
    def _lamp_goedkoop(self, nu):
        """Negatieve prijs, of bij het goedkoopste kwart van de komende 24 uur (zoals in de gezinsweergave)."""
        if self.neg_nu:
            return True
        q = int(nu) // 900 * 900
        reeks = [e for _, e in self.prijzen.reeks(q, q + 24 * 3600) if e is not None]
        prijs = self.prijzen.epex_op(nu)
        return prijs is not None and len(reeks) >= 8 and prijs <= sorted(reeks)[len(reeks) // 4]

    def _lamp_kies(self, nu, ber):
        """(kleur, reden) die nu hoort bij het netvermogen."""
        s, net = self.settings, self.net_w
        # Dreigt tot het weer onder je doel min de marge zit, anders knippert de lamp rond de grens
        grens = ber["doel_effectief_w"] if self._lamp_piek else self.doel_w(nu)
        self._lamp_piek = ber["prognose_w"] > grens
        if net >= -NUL_BAND_W:
            self._lamp_terug_sinds = None
        elif self._lamp_terug_sinds is None:
            self._lamp_terug_sinds = nu
        if s["lamp_piek"] and self._lamp_piek:
            return "rood", "piek"
        if abs(net) <= NUL_BAND_W:
            kleur = "wit"
        elif net < 0:
            if self.lamp_kleur in (None, "groen") or nu - self._lamp_terug_sinds >= GROEN_NA_S:
                return "groen", "injectie"
            kleur = "wit"
        elif net <= s["lamp_geel_w"]:
            kleur = "blauw"
        elif net <= s["lamp_rood_w"]:
            return "geel", "afname"
        else:
            return "rood", "afname"
        if s["lamp_goedkoop"] and self._lamp_goedkoop(nu):
            return "groen", "goedkoop"
        return kleur, "afname"

    def _lamp_pct(self, nu, reden):
        s, uur = self.settings, datetime.fromtimestamp(nu).hour
        if not 5 <= uur < 23:
            return s["lamp_nacht_pct"]  # 's nachts ook bij een dreigende piek niet feller
        if reden == "piek":
            return 100
        return s["lamp_dag_pct"] if uur < 21 else s["lamp_avond_pct"]

    # ------------------------------------------------------- sturen
    def _lamp_sturen(self, nu, ber):
        s = self.settings
        lampen = list(s["lamp_entiteiten"]) if s["lamp_actief"] else []
        if lampen and self.net_w is not None and self.verbonden():
            nieuw = self._lamp_kies(nu, ber)
            if self.lamp_kleur is None or nieuw[0] == self.lamp_kleur:
                self.lamp_kleur, self.lamp_reden = nieuw
                self._lamp_kandidaat = None
            elif nieuw[0] != self._lamp_kandidaat:
                self._lamp_kandidaat, self._lamp_sinds = nieuw[0], nu
            elif nu - self._lamp_sinds >= STABIEL_S:
                self.lamp_kleur, self.lamp_reden = nieuw
                self._lamp_kandidaat = None
        elif not lampen:
            self.lamp_weg, self.lamp_uit = [], []
            self.lamp_kleur, self.lamp_reden, self._lamp_kandidaat = None, "", None
        if self.ha.droog or self._lamp_bezig or nu < self._lamp_wacht_tot:
            return
        # Uitgezet of een lamp weggehaald: die lampen doven
        weg = [x for x in self.lamp_gestuurd.get("lampen") or [] if x not in lampen]
        if weg:
            rest = [x for x in self.lamp_gestuurd["lampen"] if x in lampen]
            self._lamp_opdracht("turn_off", {"entity_id": weg}, {**self.lamp_gestuurd, "lampen": rest} if rest else {})
            return
        if not lampen or self.lamp_kleur is None or not self.verbonden() \
                or datetime.fromtimestamp(nu).hour == PAUZE_UUR:
            return
        doel = {"lampen": lampen, "rgb": list(KLEUREN[self.lamp_kleur]), "pct": self._lamp_pct(nu, self.lamp_reden)}
        if doel != self.lamp_gestuurd:
            self._lamp_opdracht("turn_on", {"entity_id": lampen, "rgb_color": doel["rgb"],
                                            "brightness_pct": doel["pct"]}, doel)
            self._lamp_nagekeken, self._lamp_herstel_n, self.lamp_strijd = nu, 0, False
            self._lamp_gekeken, self.lamp_uit = nu, []  # een opdracht steekt ze allemaal aan
        elif nu - self._lamp_gekeken >= BEREIKBAAR_S:
            self._lamp_gekeken = nu
            kleur = nu - self._lamp_nagekeken >= NAKIJKEN_S and not self.lamp_strijd
            if kleur:
                self._lamp_nagekeken = nu
            self._lamp_nakijken(doel, kleur)

    def _lamp_bereikbaar(self, doel):
        """Leest de lampen: {id: toestand} van wie bereikbaar is. Een opdracht aan een onbereikbare lamp gaat in Home
        Assistant stil verloren; komt ze terug, dan krijgt ze haar kleur opnieuw, ook als ze uit terugkomt."""
        st, weg = {}, []
        for x in doel["lampen"]:
            try:
                t = self.ha.toestand(x)
            except RuntimeError as e:
                if "HTTP 404" not in str(e):
                    raise
                t = {"state": "unavailable"}  # bestaat niet (meer) in Home Assistant
            if t.get("state") in ("unavailable", "unknown", None):
                weg.append(x)
            else:
                st[x] = t
        nieuw = [x for x in weg if x not in self.lamp_weg]
        terug = [x for x in self.lamp_weg if x in st]
        if nieuw:
            self.gebeurtenis(f"Netlamp niet bereikbaar in Home Assistant: {', '.join(nieuw)}")
        if terug:
            self.ha.dienst("light", "turn_on", {"entity_id": terug, "rgb_color": doel["rgb"],
                                                "brightness_pct": doel["pct"]})
            self.gebeurtenis(f"Netlamp weer bereikbaar: {', '.join(terug)}")
        self.lamp_weg = weg
        self.lamp_uit = [x for x, t in st.items() if t.get("state") == "off" and x not in terug]
        return {x: t for x, t in st.items() if x not in terug}

    def _lamp_nakijken(self, doel, kleur=True):
        self._lamp_bezig = True

        def doe():
            try:
                lampen = self._lamp_bereikbaar(doel)
                if not kleur:
                    return
                fout = [x for x, t in lampen.items() if not kleur_klopt(t, doel["rgb"])]
                if not fout:
                    self._lamp_herstel_n = 0
                elif self._lamp_herstel_n >= MAX_HERSTEL:
                    self.lamp_strijd = True
                    log.warning("Netlamp: de kleur wordt telkens door iets anders gewijzigd")
                else:
                    self._lamp_herstel_n += 1
                    self.ha.dienst("light", "turn_on", {"entity_id": fout, "rgb_color": doel["rgb"],
                                                        "brightness_pct": doel["pct"]})
            except Exception as e:  # noqa: BLE001
                log.info("Netlamp nakijken: %s", e)
            finally:
                self._lamp_bezig = False
        threading.Thread(target=doe, daemon=True).start()

    def _lamp_opdracht(self, dienst, data, daarna):
        """Apart van de regellus: een trage of onbereikbare lamp mag de piekbewaking nooit ophouden."""
        self._lamp_bezig = True
        van = self.lamp_gestuurd

        def doe():
            try:
                if dienst == "turn_on":
                    self._lamp_verkleuren(data, van)
                else:
                    self.ha.dienst("light", dienst, data)
                self.lamp_gestuurd, self.lamp_fout = daarna, ""
            except Exception as e:  # noqa: BLE001
                if not self.lamp_fout:
                    log.warning("Netlamp sturen mislukt: %s", e)
                self.lamp_fout = str(e)[:200]
                self._lamp_wacht_tot = time.time() + OPNIEUW_S
            finally:
                self._lamp_bezig = False
        threading.Thread(target=doe, daemon=True).start()

    def _lamp_verkleuren(self, data, van):
        """Vloeiend naar de nieuwe kleur. Kan de lamp dat zelf, dan doet zij het; anders sturen we tussenkleuren.
        Die gaan rechtstreeks van rood/groen/blauw naar rood/groen/blauw, dus nooit langs groen van blauw naar geel."""
        duur = self.settings["lamp_overgang_s"]
        zelf, stappen = [], []
        for x in data["entity_id"]:
            st = {}
            if duur:
                try:
                    st = self.ha.toestand(x)
                except Exception as e:  # noqa: BLE001
                    log.info("Netlamp %s lezen: %s", x, e)
            kan = int((st.get("attributes") or {}).get("supported_features") or 0) & KAN_OVERGANG
            # Een lamp die uit staat of nog niet door ons gekleurd was heeft geen beginkleur: meteen goed zetten
            if kan or not duur or st.get("state") != "on" or x not in (van.get("lampen") or []):
                zelf.append(x)
            else:
                stappen.append(x)
        if zelf:
            self.ha.dienst("light", "turn_on", {**data, "entity_id": zelf, **({"transition": duur} if duur else {})})
        if not stappen:
            return
        begin = time.monotonic()
        while not self.stoppen:
            # Volgens de klok en niet per stap: een trage lamp krijgt minder tussenkleuren, geen langere overgang
            f = (time.monotonic() - begin + STAP_S) / duur
            if f >= 1:
                break
            t0 = time.monotonic()
            self.ha.dienst("light", "turn_on", {
                "entity_id": stappen,
                "rgb_color": [round(a + (b - a) * f) for a, b in zip(van["rgb"], data["rgb_color"])],
                "brightness_pct": round(van["pct"] + (data["brightness_pct"] - van["pct"]) * f)})
            time.sleep(max(STAP_S - (time.monotonic() - t0), 0.05))
        self.ha.dienst("light", "turn_on", {**data, "entity_id": stappen})

    def lamp_status(self, nu):
        return {"kleur": self.lamp_kleur, "reden": self.lamp_reden, "fout": self.lamp_fout, "strijd": self.lamp_strijd,
                "weg": [x for x in self.lamp_weg if x in self.settings["lamp_entiteiten"]],
                "uit": [x for x in self.lamp_uit if x in self.settings["lamp_entiteiten"]],
                "pct": None if self.lamp_kleur is None else self._lamp_pct(nu, self.lamp_reden),
                "pauze": datetime.fromtimestamp(nu).hour == PAUZE_UUR}
