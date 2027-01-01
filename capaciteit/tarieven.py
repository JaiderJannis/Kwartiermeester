"""Nettarieven en accijns voor Vlaanderen, per jaar en per netgebied van Fluvius.

Bronnen: tarieflijsten 'Distributienettarieven elektriciteit' van de Vlaamse Nutsregulator (laagspanning, digitale
meter) en de wet van 25 oktober 2026 betreffende de energienorm (bijzondere accijns). Elk jaar in december aanvullen.
"""
NETGEBIEDEN = {
    "antwerpen": "Fluvius Antwerpen", "halle_vilvoorde": "Fluvius Halle-Vilvoorde", "imewo": "Fluvius Imewo",
    "kempen": "Fluvius Kempen", "limburg": "Fluvius Limburg", "midden_vlaanderen": "Fluvius Midden-Vlaanderen",
    "west": "Fluvius West", "zenne_dijle": "Fluvius Zenne-Dijle",
}
# jaar → netgebied → (capaciteitstarief in €/kW/jaar incl. 6 % btw, afname in €/kWh excl. btw: netgebruik +
# openbare dienstverplichtingen + toeslagen)
NETTARIEVEN = {
    2026: {"antwerpen": (52.37, 0.05047), "halle_vilvoorde": (59.41, 0.05321), "imewo": (57.45, 0.05226),
           "kempen": (59.58, 0.05981), "limburg": (51.99, 0.05425), "midden_vlaanderen": (53.13, 0.04981),
           "west": (60.53, 0.06321), "zenne_dijle": (59.49, 0.05538)},
    2027: {"antwerpen": (57.10, 0.05359), "halle_vilvoorde": (63.36, 0.05566), "imewo": (61.02, 0.05543),
           "kempen": (64.92, 0.06464), "limburg": (57.46, 0.05892), "midden_vlaanderen": (59.02, 0.05671),
           "west": (66.20, 0.06807), "zenne_dijle": (62.39, 0.05853)},
}
# Bijzondere accijns voor gezinnen, €/kWh excl. btw: het bedrag dat op het einde van het jaar geldt
ACCIJNS = {2026: 0.0422, 2027: 0.0392}
# Wat een gezin aan heffingen betaalt vanaf een datum, €/kWh excl. btw: bijzondere accijns + bijdrage op de energie
# (die laatste is op 1 augustus 2026 op nul gezet). Programmawet van 30 mei 2026 en wet van 25 oktober 2026.
HEFFING_VANAF = (("2026-01-01", 0.04941), ("2026-08-01", 0.0460), ("2026-11-01", 0.0422), ("2027-01-01", 0.0392))
# Tarief databeheer, € per jaar incl. 6 % btw, gelijk in elk netgebied
DATABEHEER = {2026: 18.92, 2027: 19.59}


def cap_tarief(netgebied, jaar):
    """Capaciteitstarief (€/kW/jaar incl. btw) van een jaar; None als netgebied of jaar niet gekend is."""
    rij = NETTARIEVEN.get(int(jaar), {}).get(netgebied)
    return rij[0] if rij else None


def net_kwh(netgebied, jaar):
    """Nettarief per kWh (excl. btw) van een jaar; None als netgebied of jaar niet gekend is."""
    rij = NETTARIEVEN.get(int(jaar), {}).get(netgebied)
    return rij[1] if rij else None


def heffing_kwh(dag):
    """Heffingen per kWh (excl. btw) op een dag 'jjjj-mm-dd'; None als die dag niet in de lijst zit."""
    if int(dag[:4]) > max(ACCIJNS):
        return None
    return next((t for van, t in reversed(HEFFING_VANAF) if van <= dag), None)


def databeheer(jaar):
    """Databeheer per jaar (incl. btw); voor een onbekend jaar dat van het dichtstbijzijnde jaar."""
    return DATABEHEER[min(DATABEHEER, key=lambda j: abs(j - int(jaar)))]


def verschil_kwh(netgebied, jaar):
    """Verandering per kWh (excl. btw) tegenover het jaar ervoor: (nettarief, accijns), of None."""
    nieuw, oud = (NETTARIEVEN.get(j, {}).get(netgebied) for j in (jaar, jaar - 1))
    if not nieuw or not oud or jaar not in ACCIJNS or jaar - 1 not in ACCIJNS:
        return None
    return round(nieuw[1] - oud[1], 5), round(ACCIJNS[jaar] - ACCIJNS[jaar - 1], 5)
