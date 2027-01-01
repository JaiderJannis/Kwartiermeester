"""
Netlamp: een of meer kleurenlampen tonen hoeveel stroom je van het net haalt.

Overgenomen uit de Node-RED-flow "RGB Netverbruik indicator": zelfde kleuren, grenzen, helderheid per uur en
nachtpauze, en ook hier gaat er enkel een opdracht naar de lamp als de kleur of de helderheid verandert. Zet je de
lamp zelf uit, dan blijft ze dus uit tot de volgende verandering.

Nieuw tegenover de flow: rood op volle sterkte zolang de kwartierpiek dreigt, en (als je dat wil) groen bij
goedkope stroom.
"""
import logging
import threading
import time
from datetime import datetime

log = logging.getLogger("capaciteit")

NUL_BAND_W = 30        # zo dicht bij 0 W is het "niets van of naar het net"
STABIEL_S = 4          # zo lang moet een nieuwe kleur aanhouden voor de lamp verandert
PAUZE_UUR = 4          # tussen 4 en 5 uur geen opdrachten: Home Assistant ruimt dan zijn database op
OPNIEUW_S = 60         # na een mislukte opdracht
KLEUREN = {
    "wit": (255, 255, 255),
    "groen": (0, 255, 0),
    "blauw": (0, 0, 255),
    "geel": (165, 165, 0),
    "rood": (255, 0, 0),
}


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
        if s["lamp_piek"] and self._lamp_piek:
            return "rood", "piek"
        if abs(net) <= NUL_BAND_W:
            kleur = "wit"
        elif net < 0:
            return "groen", "injectie"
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

    def _lamp_opdracht(self, dienst, data, daarna):
        """Apart van de regellus: een trage of onbereikbare lamp mag de piekbewaking nooit ophouden."""
        self._lamp_bezig = True

        def doe():
            try:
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

    def lamp_status(self, nu):
        return {"kleur": self.lamp_kleur, "reden": self.lamp_reden, "fout": self.lamp_fout,
                "pct": None if self.lamp_kleur is None else self._lamp_pct(nu, self.lamp_reden),
                "pauze": datetime.fromtimestamp(nu).hour == PAUZE_UUR}
