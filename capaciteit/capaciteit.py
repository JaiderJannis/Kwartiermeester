#!/usr/bin/env python3
"""
Kwartiermeester
===============
Energiebeheer voor Home Assistant zonder evcc:
  * houdt de kwartierpiek (capaciteitstarief, Fluvius) onder een doel
  * stuurt de laadpaal: Uit / Zon / Slim (zon + goedkope EPEX-kwartieren + plan) / Snel
  * laat de Huawei-batterij goedkoop van het net laden (forcible charge)
  * blokkeert het ontladen van de batterij zolang de auto van het net laadt
  * houdt kwartierwaarden en maandpieken bij, met een eigen webdashboard

Enkel Python 3.9+ standaardbibliotheek nodig.
"""
import hashlib
import hmac
import json
import logging
import math
import os
import html
import re
import secrets
import signal
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timedelta
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import analyse
import bronnen
import delen
import insteken
import factuur
import jaarkost
import lamp
import nacht
import piek
import planner
import tarieven
import toestellen
import waakhond
import zonalarm
import zoeker

VERSIE = "5.58.0"
analyse.VERSIE = VERSIE
BASE = os.path.dirname(os.path.abspath(__file__))
ADDON_OPTIES = "/data/options.json"
ADDON = os.path.exists(ADDON_OPTIES) and bool(os.environ.get("SUPERVISOR_TOKEN"))
CONFIG_PATH = os.environ.get("CAP_CONFIG", os.path.join(BASE, "config.json"))
# Centrale server van de maker voor "Delen met de maker" (opt-in). Leeg = functie niet beschikbaar.
CENTRALE_URL = os.environ.get("KM_CENTRALE_URL", "")
DATA_DIR = os.environ.get("CAP_DATA", "/data" if ADDON else os.path.join(BASE, "data"))
WEB_DIR = os.path.join(BASE, "web")
PRIJS_URL = os.environ.get(
    "CAP_PRIJS_URL", "https://api.energy-charts.info/price?bzn=BE&start={start}&end={einde}"
)
PRIJS_URL_RESERVE = "https://api.energy-charts.info/price?bzn=BE"

KWARTIER = 900
# Gedwongen laden/ontladen van de Huawei-batterij gaat altijd met een duur. Kwartiermeester vernieuwt de
# opdracht zolang hij ze wil. Valt hij weg (crash, herstart, mislukte stop), dan stopt de omvormer vanzelf.
GEDWONGEN_DUUR_MIN = 30
LOGBOEK_DAGEN = 90  # zo lang blijven gebeurtenissen bewaard
GEDWONGEN_VERNIEUW_S = 10 * 60
analyse.PRIJS_URL = PRIJS_URL
FLUVIUS_MINIMUM_W = 2500
SPANNING = 230

DEFAULT_CONFIG = {
    "ha_url": "http://homeassistant.local:8123",
    "ha_token": "",
    "entiteit_net": "",
    "net_omkeren": True,  # Huawei: + = injectie -> omkeren zodat + = afname
    "entiteit_batterij": "",
    "batterij_omkeren": False,  # Huawei: + = laden
    "entiteit_batterij_soc": "",
    "entiteit_batterij_max_laden": "",
    "entiteit_batterij_max_ontladen": "",
    "poort": 8095,
    "interval_s": 5,
    # Huawei rechtstreeks via Modbus TCP (zonder Home Assistant / Huawei Solar-integratie)
    "huawei_host": "",
    "huawei_poort": 502,
    "huawei_unit": 1,
    "huawei_gebruiker": "installer",
    "huawei_wachtwoord": "",   # alleen nodig om te schrijven via de wifi van de omvormer
    "huawei_proxy_poort": 502,  # doorgeefluik voor de Huawei Solar-integratie; 0 = uit
}

ENTITEIT_PATRONEN = {
    "entiteit_net": r"^sensor\.\w*(power_meter|vermogensmeter|elektriciteitsmeter|meter)\w*_(active_power|actief_vermogen|vermogen)(_\d+)?$",
    "entiteit_batterij": r"^sensor\.\w*batter\w*_(charge_discharge_power|laad_ontlaad_vermogen)(_\d+)?$",
    "entiteit_batterij_soc": r"^sensor\.\w*batter\w*_(state_of_capacity|batterijpercentage)(_\d+)?$",
    "entiteit_batterij_max_laden": r"^number\.\w*(batter|omvormer|inverter)\w*_(maximum_charging_power|maxim[a-z]*_laadvermogen)(_\d+)?$",
    "entiteit_batterij_max_ontladen": r"^number\.\w*(batter|omvormer|inverter)\w*_(maximum_discharging_power|maxim[a-z]*_(ontlaad|ontladings)vermogen)(_\d+)?$",
}

LP_MODI = ("uit", "zon", "slim", "snel")

LOGIN_HTML = """<!DOCTYPE html><html lang="nl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Kwartiermeester</title>
<link rel="manifest" href="manifest.json"><link rel="apple-touch-icon" href="icon-180.png">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="theme-color" content="#1f6f8b">
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f4f5f2;font:16px system-ui,sans-serif;color:#1d2320}
form{background:#fff;border:1px solid #e3e6e1;border-radius:16px;padding:28px;width:min(320px,86vw);text-align:center}
img{width:64px;border-radius:14px}h1{font-size:20px;margin:12px 0 4px}p{color:#6b736e;font-size:14px;margin:0 0 16px}
input{width:100%;box-sizing:border-box;font-size:24px;letter-spacing:8px;text-align:center;padding:10px;border:1px solid #e3e6e1;border-radius:10px}
button{margin-top:14px;width:100%;padding:12px;border:0;border-radius:10px;background:#1f6f8b;color:#fff;font:600 16px system-ui}
.f{color:#c8382f;font-size:14px;margin-top:10px}</style></head><body>
<form method="post" action="login"><img src="icon-192.png" alt=""><h1>Kwartiermeester</h1><p>Geef je pincode in</p>
<input name="pin" type="password" inputmode="numeric" autocomplete="current-password" autofocus>
<button>Openen</button>__FOUT__</form></body></html>"""

DEFAULT_SETTINGS = {
    # Piekbeheer
    "actief": True,
    "doel_w": 5000,
    "marge_w": 250,
    "max_boost_w": 1000,
    "waarschuwing": True,
    "notify_service": "",      # (oud: één gsm) – wordt overgezet naar notify_services
    "notify_services": [],     # alle gsm's die meldingen krijgen
    "m_stil_modus": "stil",    # tijdens stille uren: "stil" = zonder geluid afleveren, "geen" = niet sturen
    "gsm_filters": {},         # per gsm: {"uit": [onderwerpen die hij niet krijgt], "wagens": [alleen deze wagens]}
    # Prijsbron: "epex" = rechtstreeks (energy-charts.info), "ha" = prijssensor in Home Assistant
    "prijs_bron": "epex",
    "prijs_entiteit": "",
    # Prijzen: allin = (epex * vermenigvuldiger + opslag) * (1 + btw/100)
    # Energiecontracten: het contract dat vandaag loopt, bepaalt de prijsformule hieronder
    "contracten": [],
    "m_contract": True,
    "prijs_vermenigvuldiger": 1.0,
    "prijs_opslag": 0.12,
    "prijs_btw": 6.0,
    # Laadpaal
    "lp_modus": "zon",
    "lp_prijsgrens": 0.20,
    "lp_plan_actief": False,
    "lp_plan_kwh": 20.0,
    "lp_plan_vertrek": "07:00",
    "lp_zon_batterij_soc": 95,
    "lp_entiteit_stroom": "",
    "lp_entiteit_schakelaar": "",
    "lp_entiteit_vermogen": "",
    "lp_entiteit_verbonden": "",
    "lp_fasen": 3,
    "lp_min_a": 6,
    "lp_max_a": 16,
    "lp_herhaal_s": 0,  # stroom periodiek opnieuw sturen (Alfen via Modbus: 30)
    # Fasen wisselen (1/3)
    "lp_entiteit_fasen": "",
    "lp_fasen_optie_1": "1",
    "lp_fasen_optie_3": "3",
    "lp_fasen_omgekeerd": False,
    # Net: "400" = 3×400 V + N (690 W/A op 3 fasen), "230" = 3×230 V zonder neutraal (398 W/A)
    "netsoort": "400",
    # Wagens
    "voertuigen": [],
    "actief_voertuig": "",
    "lp_plan_soc": 80,
    # (oud, enkel voor overzetten naar 'voertuigen')
    "lp_entiteit_auto_soc": "",
    "auto_capaciteit_kwh": 60.0,
    "lp_min_soc": 20,
    "lp_max_soc": 100,
    # Batterij
    "batterij_sturen": True,
    "batterij_max_w": 5000,
    "batterij_max_handmatig": False,
    "batterij_reserve_w": 300,
    "bat_ontlaadblokkering": True,
    "bat_netladen": False,
    "bat_prijsgrens": 0.15,
    "bat_doel_soc": 90,
    "bat_slim": True,          # alleen de goedkoopste kwartieren, als het verschil groot genoeg is
    "bat_min_verschil": 25,    # % goedkoper dan de duurste prijs in de 24 uur erna
    "batterij_capaciteit_kwh": 10.0,
    # Zonnevoorspelling
    "zon_entiteit_vandaag_rest": "",
    "zon_entiteit_morgen": "",
    "zon_aandeel_batterij": 50,
    # Meldingen
    "rapport_maand": True,
    "melding_nieuwe_piek": True,
    # Grootverbruikers
    "verbruikers": [],
    "tabs_verbergen": [],
    "vergelijk_contracten": [],
    "lp_groen": False,             # laadplan: voorkeur voor kwartieren met veel zon/wind op het net
    "lp_groen_weging": 0.05,       # € per kWh voordeel bij 100 % hernieuwbaar
    "laad_gewest": "vlaanderen",   # voor het CREG-tarief in het laadrapport
    "laad_tarief_eigen": 0.0,      # eigen vergoeding per kWh (0 = CREG-tarief)  # andere contracten om mee te vergelijken (all-in prijzen)
    # Delen met de maker – alles standaard uit, elk apart aan te zetten
    "deel_gebruik": False,
    "deel_fouten": False,
    "deel_meekijken": False,  # tabbladen die je niet nodig hebt (bv. laadpaal als je er geen hebt)
    "auto_zoeken_gedaan": False,
    # Meldingen per onderwerp (naast waarschuwing / melding_nieuwe_piek / rapport_maand)
    "m_laadpaal": True,
    "m_auto": True,
    "m_batterij": True,
    "m_verbruikers": False,
    "m_dagrapport": False,
    "m_problemen": True,
    "m_stil": True,
    "m_stil_van": "22:00",
    "m_stil_tot": "07:00",
    # Web-app: pincode voor toegang buiten Home Assistant om (leeg = geen pincode)
    "toegang_pin": "",
    # Toestellen die je zelf start (wasmachine, droogkast…): goedkoopste starttijd + melding
    "taken": [],
    # Alleen meten: toestellen die je in het overzicht wil zien (bv. een Shelly-stekker), zonder sturen of meldingen
    "meetpunten": [],
    # Zon en gas
    "entiteit_pv": "",
    "entiteit_net_afname": "",     # bv. Niko Home Control: power_from_grid (W, altijd ≥ 0)
    "entiteit_net_injectie": "",   # bv. Niko Home Control: power_to_grid (W, altijd ≥ 0)
    "entiteit_gas": "",
    "entiteit_buitentemp": "",   # sensor in °C of een weather-entiteit
    "gas_historiek_gedaan": False,
    # Energietellers (kWh, lopen altijd door): exact verbruik, ook als de add-on even stilligt
    "teller_afname": "",
    "teller_injectie": "",
    "teller_zon": "",
    "teller_batt_laad": "",
    "teller_batt_ontlaad": "",
    "historiek_dagen": 30,
    "historiek_gedaan": False,
    "gas_prijs": 1.15,
    "m_taken": True,
    # Slim maanddoel: staat er deze maand al een hogere piek, dan kost alles daaronder niets extra
    "maanddoel_slim": True,
    "maanddoel_max_w": 8000,
    # Batterij sparen voor de dure uren
    "bat_sparen": True,
    "bat_netladen_nu": False,
    # Boven de maximumprijs maar het loont toch (dure dagen): "vraag" = melden + knop, "negeren" = gewoon laden,
    # "streng" = nooit boven de maximumprijs. bat_prijsgrens_toestaan_tot = eenmalig toegestaan tot dit tijdstip.
    "bat_prijsgrens_modus": "vraag",
    "bat_prijsgrens_toestaan_van": 0,  # het toegestane venster: alleen dáár mag het boven de maximumprijs
    "bat_prijsgrens_toestaan_tot": 0,  # nu laden van het net, ongeacht de prijs (tot bat_doel_soc, binnen het piekbudget)
    "bat_bron": "auto",        # huis van: auto (Kwartiermeester kiest) | net (batterij levert niet) | batterij
    # Eén planning voor batterij, auto en airco's (planner.py)
    "samen_plannen": True,
    # Nachtcontrole: vergeten airco's uitzetten (nacht.py)
    "airco_nacht": False,
    "airco_nacht_uur": "00:30",
    "m_airco": True,           # melding als de nachtcontrole een airco uitzette (of als dat niet lukte)
    # Insteekherinnering: 's avonds melden als een wagen die vertrekt niet aan de laadpaal hangt (insteken.py)
    "m_insteken": True,
    "insteken_uur": "20:00",
    "insteken_zon": True,      # ook een tip als er morgen veel zon over is
    "samen_airco": True,       # airco's met 'slim' kort voorverwarmen/voorkoelen vlak voor de dure uren
    "bat_spaar_verschil": 20,  # % goedkoper dan de dure uren waarvoor we sparen
    "bat_min_soc": 10,         # onder dit niveau levert de batterij niets meer
    # Netlamp: kleurt volgens het netvermogen (lamp.py)
    "lamp_actief": False,
    "lamp_entiteiten": [],
    "lamp_geel_w": 2500,
    "lamp_rood_w": 4000,
    "lamp_piek": True,         # rood op volle sterkte als de kwartierpiek dreigt
    "lamp_goedkoop": False,    # groen bij goedkope stroom, zolang je weinig van het net haalt
    "lamp_overgang_s": 3,      # zo lang duurt het verkleuren (0 = meteen)
    "lamp_dag_pct": 70,        # 5-21 uur
    "lamp_avond_pct": 50,      # 21-23 uur
    "lamp_nacht_pct": 40,      # 23-5 uur
    # Negatieve prijzen
    "neg_actief": True,
    "neg_drempel": 0.0,        # EPEX (€/kWh, zonder opslag) onder deze waarde = "negatief"
    "neg_auto": True,
    "neg_verbruikers": True,
    "neg_omvormer_beperken": False,
    "neg_entiteit_beperken": "",  # number in W (max. teruglevering); leeg = Huawei-dienst
    "m_neg": True,
    "m_batterij_zon": True,
    # Analyse en extra's (5.4.0)
    "m_prijzen": True,         # elke middag de prijzen van morgen
    "m_update": True,          # melding bij een nieuwe versie
    "update_controle": True,
    "vakantie": False,
    "vakantie_tot": "",        # JJJJ-MM-DD, leeg = tot je het uitzet
    "leveranciers": [dict(x) for x in analyse.LEVERANCIERS_STANDAARD],
    "detail_historiek_gedaan": False,
    "m_prijsalarm": True,
    "prijs_alarm": 0.0,        # €/kWh all-in; melding als de prijs daaronder zakt (0 = uit)
    "m_weekrapport": True,     # zondagavond: de week + morgen
    "auto_backup": True,       # elke week een back-up in /share/kwartiermeester
    "zon_correctie": True,     # zonnevoorspelling bijstellen met wat je panelen echt opbrachten
    "zon_alarm": True,         # waarschuwen als de panelen te weinig opbrengen (zonalarm.py)
    # Veiligheid
    "testmodus": False,             # niets sturen, alleen tonen wat hij zou doen
    "lp_entiteit_veilige_stroom": "",  # Alfen: 'veilige stroom' als Kwartiermeester niets meer stuurt
    "lp_veilige_a": 6,
    "net_controle": True,           # hoofdsensor vergelijken met de netmeter (bevroren sensor herkennen)
    "net_max_afwijking_w": 1500,
    # Injectie (teruglevering): prijs = EPEX × factor − kost
    "inj_actief": False,
    "inj_factor": 1.0,
    "inj_kost": 0.0,
    "inj_vast": 0.0,             # vaste injectievergoeding (€/kWh) als je geen dynamische injectie hebt
    # Capaciteitstarief (€ per kW per jaar, incl. btw – zie je factuur of je netbeheerder)
    "cap_tarief": 0.0,
    "netgebied": "",             # Fluvius-netgebied: het capaciteitstarief volgt dan elk jaar vanzelf (tarieven.py)
    # Verwachte jaarkost naast het voorschot (jaarkost.py)
    "voorschotten": [],          # [{"vanaf": "2026-09-01" of "", "bedrag": €/maand}]
    "afrekening_start": "",      # eerste dag van een afrekeningsjaar; schuift vanzelf elk jaar door
    "voorschot_gas": False,      # het voorschot is voor stroom én gas
    # Vergelijking met een vast contract
    "vast_prijs": 0.0,
    "vast_injectie": 0.0,
    # Batterij: slijtage en verkopen bij hoge prijs
    "bat_slijtage": 0.02,        # €/kWh die door de batterij gaat
    "bat_verkopen": False,
    "bat_verkoop_drempel": 0.25, # injectieprijs €/kWh
    "bat_verkoop_min_soc": 40,
    "zon_aandeel_auto": 50,      # % van de verwachte zon tot het vertrek waarop het laadplan mag rekenen
    "entiteit_co2": "",          # g CO2/kWh van het net (bv. de Electricity Maps-integratie)    # max. 1× per dag: batterij laadt met zon, en batterij vol
    # Koppeling terug naar Home Assistant
    "ha_sensoren": True,
    "mqtt_actief": True,       # Kwartiermeester als apparaat via MQTT (als er een broker is)
    "ha_modus_helper": "input_select.kwartiermeester_laadmodus",
}

# Maximaal vast bedrag per kWh voor het terugbetalen van thuisladen van een bedrijfswagen (CREG-tarief,
# FOD Financiën), in €/kWh per kwartaal en gewest. Bron: gepubliceerde bedragen (Partena/Securex/FLEET).
CREG_TARIEVEN = {
    "2025-4": {"vlaanderen": 0.3070, "brussel": 0.3356, "wallonie": 0.3457},
    "2026-1": {"vlaanderen": 0.3132, "brussel": 0.3426, "wallonie": 0.3523},
    "2026-2": {"vlaanderen": 0.3191, "brussel": 0.3555, "wallonie": 0.3636},
    "2026-3": {"vlaanderen": 0.3222, "brussel": 0.3719, "wallonie": 0.3783},
    "2026-4": {"vlaanderen": 0.3225, "brussel": 0.3688, "wallonie": 0.3779},
    "2027-1": {"vlaanderen": 0.3616, "brussel": 0.4136, "wallonie": 0.4188},
}

CREG_VOORBEHOUD = set()


def creg_tarief(maand, gewest="vlaanderen"):
    """CREG-tarief voor een maand ('2026-11'); onbekend kwartaal → laatst bekende, met vlag."""
    j, m = (int(x) for x in maand.split("-"))
    sleutel = f"{j}-{(m - 1) // 3 + 1}"
    if sleutel in CREG_TARIEVEN:
        return CREG_TARIEVEN[sleutel].get(gewest), True
    laatste = sorted(CREG_TARIEVEN, key=lambda k: tuple(int(x) for x in k.split("-")))[-1]
    return CREG_TARIEVEN[laatste].get(gewest), False


TABS_VERBERGBAAR = ("laadpaal", "batterij", "verbruikers", "airco", "kosten", "analyse", "logboek")

GRENZEN = {
    "lamp_geel_w": (100, 20000), "lamp_rood_w": (200, 25000),
    "lamp_overgang_s": (0, 10), "lamp_dag_pct": (1, 100), "lamp_avond_pct": (1, 100), "lamp_nacht_pct": (1, 100),
    "prijs_alarm": (0, 1),
    "doel_w": (2500, 20000), "marge_w": (0, 2000), "max_boost_w": (0, 5000),
    "prijs_vermenigvuldiger": (0, 5), "prijs_opslag": (-1, 2), "prijs_btw": (0, 30),
    "lp_prijsgrens": (-1, 2), "lp_plan_kwh": (0, 150), "lp_zon_batterij_soc": (0, 101),
    "lp_fasen": (1, 3), "lp_min_a": (1, 32), "lp_max_a": (1, 63), "lp_herhaal_s": (0, 600),
    "batterij_max_w": (0, 15000), "batterij_reserve_w": (0, 3000), "laad_tarief_eigen": (0, 2), "lp_groen_weging": (0, 1),
    "bat_prijsgrens": (-1, 2), "bat_doel_soc": (10, 100), "bat_min_verschil": (0, 80),
    "gas_prijs": (0, 10), "auto_capaciteit_kwh": (5, 200), "lp_plan_soc": (10, 100), "lp_min_soc": (0, 100),
    "lp_max_soc": (10, 100), "batterij_capaciteit_kwh": (1, 100), "zon_aandeel_batterij": (0, 100),
    "maanddoel_max_w": (2500, 25000), "lp_veilige_a": (0, 32), "net_max_afwijking_w": (300, 10000),
    "zon_aandeel_auto": (0, 100), "historiek_dagen": (0, 400), "inj_factor": (0, 2), "inj_kost": (-1, 1), "inj_vast": (-1, 1), "cap_tarief": (0, 500), "vast_prijs": (0, 2),
    "vast_injectie": (0, 2), "bat_slijtage": (0, 0.5), "bat_verkoop_drempel": (0, 5), "bat_verkoop_min_soc": (5, 100), "bat_spaar_verschil": (0, 80), "bat_min_soc": (0, 90), "neg_drempel": (-1, 1),
}

VB_MODI = ("zon", "goedkoop", "zon_goedkoop", "uren", "piek")
# Velden van een energiecontract en hun grenzen; ze worden overgenomen in de gewone prijsinstellingen
CONTRACT_GETALLEN = {"prijs_vermenigvuldiger": (0, 5), "prijs_opslag": (-1, 2), "prijs_btw": (0, 30), "vaste_kost": (0, 1000),
                     "inj_factor": (0, 2), "inj_kost": (-1, 1), "inj_vast": (-1, 1), "gas_prijs": (0, 10)}
CONTRACT_STANDAARD = {"naam": "Mijn contract", "leverancier": "", "start": "", "einde": "", "inj_actief": False,
                      "prijs_vermenigvuldiger": 1.0, "prijs_opslag": 0.12, "prijs_btw": 6.0, "vaste_kost": 0.0,
                      "inj_factor": 1.0, "inj_kost": 0.0, "inj_vast": 0.0, "gas_prijs": 1.15}
TELLERS = {"afname": "teller_afname", "injectie": "teller_injectie", "zon": "teller_zon",
           "batt_laad": "teller_batt_laad", "batt_ontlaad": "teller_batt_ontlaad"}
TAAK_STANDAARD = {"naam": "Wasmachine", "duur_min": 120, "vermogen_w": 2000, "actief": True, "melden": True, "vermogen_sensor": "",
                  "niet_voor": "07:00", "klaar_tegen": "23:00"}
AUTO_STANDAARD = {"naam": "Mijn auto", "capaciteit_kwh": 60.0, "soc_entiteit": "", "verbonden_entiteit": "",
                  "min_soc": 20, "max_soc": 100, "vertrek": {}, "bereik_entiteit": "", "verbruik_kwh_100km": 17.0,
                  "km_entiteit": "", "verbruik_gemeten": None, "laaddoel_entiteit": "", "klimaat_entiteit": "",
                  "voorverwarmen_min": 0}
LAAD_RENDEMENT = 0.9  # zolang het laadverlies van een wagen niet gemeten is
DAGEN = ("ma", "di", "wo", "do", "vr", "za", "zo")
# Meldingsdiensten die geen gsm zijn: send_message wil een entiteit en geen extra opmaak (HTTP 400),
# notify.notify stuurt naar alle toestellen tegelijk (dubbel), persistent_notification is alleen in HA.
GEEN_GSM = {"notify.send_message", "notify.notify", "notify.persistent_notification"}
VERBONDEN_JA = {"on", "true", "connected", "plugged", "plugged_in", "ingeplugd", "verbonden", "charging",
                "laden", "aan", "yes", "ja", "1"}
KOSTEN_VELDEN = ("afname_kwh", "afname_eur", "injectie_kwh", "auto_kwh", "auto_net_kwh", "auto_net_eur",
                 "zon_kwh", "verbruik_kwh", "zon_eigen_kwh", "zon_huis_kwh", "batt_huis_kwh", "net_huis_kwh", "batt_laad_kwh", "batt_ontlaad_kwh", "gas_m3", "gas_eur",
                 "auto_zon_kwh", "auto_ref_eur", "batterij_net_kwh", "batterij_net_eur", "zon_eur", "batt_huis_eur",
                 "injectie_eur", "verkocht_kwh", "verkocht_eur", "co2_kg", "vaste_eur")
MAANDEN = ("januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
           "september", "oktober", "november", "december")
VB_STANDAARD = {"naam": "Verbruiker", "schakelaar": "", "vermogen_w": 2000, "vermogen_sensor": "", "uren_per_dag": 3,
                "modus": "zon", "prijsgrens": 0.15, "afschakelen": True, "min_aan_min": 10,
                "min_uit_min": 5, "actief": True}

NIET_VERBONDEN = {"off", "disconnected", "available", "unavailable", "unknown", "idle",
                  "niet verbonden", "beschikbaar", "uit", "not_connected", "a", "ready",
                  # Alfen (status_code_socket_1) zonder auto aan de kabel
                  "booting", "check mains", "suspended ev disconnected", "in operative"}

log = logging.getLogger("capaciteit")


def w_tekst(w):
    """Vermogen als tekst in W met Belgische duizendtallen: 3400 → '3.400 W'."""
    return f"{round(w or 0):,}".replace(",", ".") + " W"


def kwartier_start(ts):
    return int(ts // KWARTIER * KWARTIER)


def lokale_tijd(ts, fmt="%H:%M"):
    return datetime.fromtimestamp(ts).strftime(fmt)


def volgende_vertrek(nu, hhmm):
    try:
        uur, minuut = (int(x) for x in hhmm.split(":"))
    except ValueError:
        uur, minuut = 7, 0
    d = datetime.fromtimestamp(nu).replace(hour=uur, minute=minuut, second=0, microsecond=0)
    if d.timestamp() <= nu:
        d += timedelta(days=1)
    return d.timestamp()


def volgende_vertrek_wagen(nu, wagen):
    """Eerstvolgende vertrek uit het weekschema van een wagen: (tijdstip, laaddoel %) of None."""
    schema = (wagen or {}).get("vertrek") or {}
    basis = datetime.fromtimestamp(nu)
    for i in range(8):
        d = basis + timedelta(days=i)
        regel = schema.get(str(d.weekday()))
        if not regel or not regel.get("aan"):
            continue
        try:
            uur, minuut = (int(x) for x in regel["tijd"].split(":"))
        except (KeyError, ValueError):
            continue
        t = d.replace(hour=uur, minute=minuut, second=0, microsecond=0).timestamp()
        if t > nu:
            return t, float(regel.get("soc", 80))
    return None


# ---------------------------------------------------------------------------
#  Opslag
# ---------------------------------------------------------------------------
class JsonBestand:
    def __init__(self, pad, standaard):
        self.pad = pad
        self.standaard = standaard

    def laden(self):
        data = dict(self.standaard)
        try:
            with open(self.pad, encoding="utf-8") as f:
                data.update(json.load(f))
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001
            log.warning("Kon %s niet lezen: %s", self.pad, e)
        return data

    def bewaren(self, data):
        tmp = self.pad + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.pad)


class Database:
    def __init__(self, pad):
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(pad, check_same_thread=False)
        self.conn.execute("CREATE TABLE IF NOT EXISTS kwartier (ts INTEGER PRIMARY KEY, gem_w REAL NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS kosten (dag TEXT PRIMARY KEY, data TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS sessies (start INTEGER PRIMARY KEY, data TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS piek (ts INTEGER PRIMARY KEY, data TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS detail (ts INTEGER PRIMARY KEY, data TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS gebeurtenis (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
                          "soort TEXT NOT NULL, tekst TEXT NOT NULL)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS gebeurtenis_ts ON gebeurtenis (ts)")
        self.conn.commit()

    def gebeurtenis_opslaan(self, ts, soort, tekst):
        with self.lock:
            self.conn.execute("INSERT INTO gebeurtenis (ts, soort, tekst) VALUES (?, ?, ?)", (ts, soort, tekst[:500]))
            self.conn.commit()

    def gebeurtenissen(self, sinds_ts, soort="", zoek="", limiet=2000):
        sql, args = "SELECT ts, soort, tekst FROM gebeurtenis WHERE ts >= ?", [sinds_ts]
        if soort:
            sql += " AND soort = ?"
            args.append(soort)
        if zoek:
            sql += " AND tekst LIKE ? ESCAPE '\\'"
            args.append("%" + zoek.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        args.append(int(limiet))
        with self.lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [{"ts": r[0], "soort": r[1], "tekst": r[2]} for r in rows]

    def gebeurtenissen_opruimen(self, voor_ts):
        with self.lock:
            self.conn.execute("DELETE FROM gebeurtenis WHERE ts < ?", (voor_ts,))
            self.conn.commit()

    def detail_opslaan(self, ts, data):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO detail (ts, data) VALUES (?, ?)", (int(ts), json.dumps(data)))
            self.conn.commit()

    def piek_opslaan(self, ts, data):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO piek (ts, data) VALUES (?, ?)", (int(ts), json.dumps(data)))
            self.conn.commit()

    def piek(self, ts):
        with self.lock:
            r = self.conn.execute("SELECT data FROM piek WHERE ts = ?", (int(ts),)).fetchone()
        return json.loads(r[0]) if r else None

    def details_aanvullen(self, rijen):
        """Alleen kwartieren die er nog niet zijn (gemeten waarden gaan voor)."""
        with self.lock:
            self.conn.executemany("INSERT OR IGNORE INTO detail (ts, data) VALUES (?, ?)",
                                  [(int(q), json.dumps(d)) for q, d in rijen])
            self.conn.commit()

    def details(self, sinds_ts, tot_ts=None):
        with self.lock:
            rows = self.conn.execute("SELECT ts, data FROM detail WHERE ts >= ? AND ts < ? ORDER BY ts",
                                     (int(sinds_ts), int(tot_ts or 4e9))).fetchall()
        return [{"ts": r[0], **json.loads(r[1])} for r in rows]

    def sessie_opslaan(self, sessie):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO sessies (start, data) VALUES (?, ?)",
                              (int(sessie["start"]), json.dumps(sessie)))
            self.conn.commit()

    def alles(self):
        with self.lock:
            return {"kwartier": self.conn.execute("SELECT ts, gem_w FROM kwartier").fetchall(),
                    "kosten": self.conn.execute("SELECT dag, data FROM kosten").fetchall(),
                    "sessies": self.conn.execute("SELECT start, data FROM sessies").fetchall(),
                    "detail": self.conn.execute("SELECT ts, data FROM detail").fetchall(),
                    "piek": self.conn.execute("SELECT ts, data FROM piek").fetchall()}

    def alles_terugzetten(self, g):
        with self.lock:
            self.conn.executemany("INSERT OR REPLACE INTO kwartier (ts, gem_w) VALUES (?, ?)",
                                  [(int(a), float(b)) for a, b in g.get("kwartier") or []])
            self.conn.executemany("INSERT OR REPLACE INTO kosten (dag, data) VALUES (?, ?)",
                                  [(str(a), str(b)) for a, b in g.get("kosten") or []])
            self.conn.executemany("INSERT OR REPLACE INTO sessies (start, data) VALUES (?, ?)",
                                  [(int(a), str(b)) for a, b in g.get("sessies") or []])
            self.conn.executemany("INSERT OR REPLACE INTO detail (ts, data) VALUES (?, ?)",
                                  [(int(a), str(b)) for a, b in g.get("detail") or []])
            self.conn.executemany("INSERT OR REPLACE INTO piek (ts, data) VALUES (?, ?)",
                                  [(int(a), str(b)) for a, b in g.get("piek") or []])
            self.conn.commit()

    def sessies(self, sinds_ts=0):
        with self.lock:
            rows = self.conn.execute("SELECT data FROM sessies WHERE start >= ? ORDER BY start", (sinds_ts,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def kosten_opslaan(self, dag, data):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO kosten (dag, data) VALUES (?, ?)", (dag, json.dumps(data)))
            self.conn.commit()

    def kosten_dag(self, dag):
        with self.lock:
            r = self.conn.execute("SELECT data FROM kosten WHERE dag = ?", (dag,)).fetchone()
        return json.loads(r[0]) if r else None

    def kosten_dagen(self, vanaf_dag):
        with self.lock:
            rows = self.conn.execute(
                "SELECT dag, data FROM kosten WHERE dag >= ? ORDER BY dag", (vanaf_dag,)).fetchall()
        return [{"dag": d, **json.loads(x)} for d, x in rows]

    def kwartier_opslaan(self, ts, gem_w):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO kwartier (ts, gem_w) VALUES (?, ?)", (ts, gem_w))
            self.conn.commit()

    def kwartieren(self, sinds_ts):
        with self.lock:
            rows = self.conn.execute(
                "SELECT ts, gem_w FROM kwartier WHERE ts >= ? ORDER BY ts", (sinds_ts,)).fetchall()
        return [{"ts": r[0], "gem_w": round(r[1])} for r in rows]

    def maandpieken(self, aantal=13):
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT m, gem_w, ts FROM (
                  SELECT strftime('%Y-%m', ts, 'unixepoch', 'localtime') AS m, gem_w, ts,
                         ROW_NUMBER() OVER (
                           PARTITION BY strftime('%Y-%m', ts, 'unixepoch', 'localtime')
                           ORDER BY gem_w DESC) AS rn
                  FROM kwartier)
                WHERE rn = 1 ORDER BY m DESC LIMIT ?
                """, (aantal,)).fetchall()
        return [{"maand": r[0], "piek_w": round(r[1]), "ts": r[2]} for r in reversed(rows)]


# ---------------------------------------------------------------------------
#  Home Assistant
# ---------------------------------------------------------------------------
class HomeAssistant:
    """Toegang tot Home Assistant, plus de lokale bronnen (bronnen.py) die zich als HA-entiteiten voordoen.
    Zonder url/token werkt alleen het lokale deel."""

    def __init__(self, url, token, lokaal=None):
        self.url = (url or "").rstrip("/")
        self.token = token or ""
        self.actief = bool(self.url and self.token and "PLAK" not in self.token)
        self.lokaal = lokaal  # bv. bronnen.HuaweiLokaal

    def _lokaal_voor(self, entiteit):
        return self.lokaal if self.lokaal and self.lokaal.eigen(entiteit) else None

    def _req(self, methode, pad, body=None, ruw=False):
        if not self.actief:
            raise RuntimeError("geen Home Assistant gekoppeld")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.url + pad, method=methode, data=data,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                inhoud = r.read()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode(errors="replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(f"HTTP {e.code} {e.reason}: {detail}".strip()) from None
        if ruw:
            return inhoud.decode()
        return json.loads(inhoud) if inhoud else None

    def toestand(self, entiteit):
        bron = self._lokaal_voor(entiteit)
        if bron:
            return bron.toestand(entiteit)
        return self._req("GET", "/api/states/" + entiteit)

    def vermogen_w(self, entiteit):
        st = self.toestand(entiteit)
        waarde = float(st["state"])
        if (st.get("attributes") or {}).get("unit_of_measurement") == "kW":
            waarde *= 1000
        return waarde

    def getal(self, entiteit):
        return float(self.toestand(entiteit)["state"])

    def alle_toestanden(self):
        lokaal = self.lokaal.alle_toestanden() if self.lokaal else []
        if not self.actief:
            return lokaal
        return lokaal + (self._req("GET", "/api/states") or [])

    def meld_diensten(self):
        if not self.actief:
            return []
        for d in self._req("GET", "/api/services") or []:
            if d.get("domain") == "notify":
                return sorted("notify." + n for n in d.get("services", {}))
        return []

    def template(self, tekst):
        if self.lokaal:
            # Alleen de eenvoudige vormen die Kwartiermeester zelf gebruikt: device_id('x') van een lokale
            # entiteit, of de selects van dat apparaat (die er niet zijn). Andere sjablonen gaan naar HA.
            m = re.fullmatch(r"\{\{ device_id\('([^']+)'\) \}\}", tekst.strip())
            if m and self.lokaal.eigen(m.group(1)):
                return self.lokaal.APPARAAT
            m = re.match(r"\{\{ device_entities\(device_id\('([^']+)'\)\)", tekst.strip())
            if m and self.lokaal.eigen(m.group(1)):
                return ""
        return self._req("POST", "/api/template", {"template": tekst}, ruw=True).strip()

    droog = False              # testmodus: niets sturen
    bij_droog = None           # callback(tekst) om te tonen wat er gestuurd zou worden
    DROOG_TOEGELATEN = ("notify", "persistent_notification", "automation")

    def dienst(self, domein, dienst, data, veilig=False):
        """veilig=True: een herstellende actie (stoppen, limiet terugzetten) die ook in testmodus doorgaat,
        zodat testmodus nooit een lopende opdracht op de omvormer achterlaat."""
        if self.droog and not veilig and domein not in self.DROOG_TOEGELATEN:
            if self.bij_droog:
                doel = data.get("entity_id") or data.get("device_id") or ""
                waarde = data.get("value", data.get("option", data.get("power", "")))
                self.bij_droog(f"{domein}.{dienst} {doel} {waarde}".strip())
            return None
        if self.lokaal and self.lokaal.eigen_dienst(domein, data):
            return self.lokaal.dienst(domein, dienst, data)
        return self._req("POST", f"/api/services/{domein}/{dienst}", data)


# ---------------------------------------------------------------------------
#  EPEX-prijzen (België, day-ahead)
# ---------------------------------------------------------------------------
class Prijzen:
    def __init__(self):
        self.lock = threading.Lock()
        self.epex = {}  # kwartier-ts -> EUR/kWh
        self.laatst_opgehaald = 0.0
        self.fout = None
        self.bron = None

    def nodig(self, nu):
        if nu - self.laatst_opgehaald > 3600:
            return True
        # Na 13u de prijzen van morgen ophalen zodra ze er zijn (elke 15 min proberen)
        morgen = kwartier_start(volgende_vertrek(nu, "00:00") + 12 * 3600)
        return datetime.fromtimestamp(nu).hour >= 13 and morgen not in self.epex \
            and nu - self.laatst_opgehaald > 900

    def _download(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "kwartiermeester/" + VERSIE})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read())
        if not data.get("unix_seconds") or not data.get("price"):
            raise ValueError("lege prijslijst ontvangen")
        return data

    def ophalen(self):
        vandaag = datetime.now().date()
        url = PRIJS_URL.format(start=(vandaag - timedelta(days=1)).isoformat(),
                               einde=(vandaag + timedelta(days=2)).isoformat())
        try:
            try:
                data = self._download(url)
            except Exception as e1:  # noqa: BLE001
                log.warning("Prijzen ophalen mislukt (%s), reserve-adres proberen", e1)
                data = self._download(PRIJS_URL_RESERVE)
            tijden, prijzen = data["unix_seconds"], data["price"]
            nieuw = {}
            stap = (tijden[1] - tijden[0]) if len(tijden) > 1 else 3600
            for i, (t, p) in enumerate(zip(tijden, prijzen)):
                if p is None:
                    continue
                duur = (tijden[i + 1] - t) if i + 1 < len(tijden) else stap
                for q in range(int(t), int(t + duur), KWARTIER):
                    nieuw[kwartier_start(q)] = p / 1000.0  # EUR/MWh -> EUR/kWh
            with self.lock:
                self.epex.update(nieuw)
                grens = time.time() - 2 * 86400
                self.epex = {k: v for k, v in self.epex.items() if k >= grens}
            self.fout = None
            self.laatst_goed = time.time()
            log.info("EPEX-prijzen opgehaald: %d kwartieren", len(nieuw))
        except Exception as e:  # noqa: BLE001
            self.fout = f"Prijzen ophalen mislukt: {e}"
            log.warning(self.fout)
        finally:
            self.laatst_opgehaald = time.time()

    def dag_gemiddelden(self, van_dag, tot_dag):
        """Gemiddelde EPEX-prijs per kalenderdag (€/kWh) voor een periode in het verleden."""
        data = self._download(PRIJS_URL.format(start=van_dag.isoformat(), einde=(tot_dag + timedelta(days=1)).isoformat()))
        per_dag = {}
        for t, p in zip(data["unix_seconds"], data["price"]):
            if p is not None:
                per_dag.setdefault(lokale_tijd(t, "%Y-%m-%d"), []).append(p / 1000.0)
        return {d: sum(v) / len(v) for d, v in per_dag.items()}

    def uit_home_assistant(self, toestand):
        """Prijzen uit een HA-sensor (Nord Pool, EPEX Spot, ENTSO-e, …) in €/kWh."""
        attr = toestand.get("attributes") or {}
        eenheid = str(attr.get("unit_of_measurement") or "").lower()
        deler = 1000.0 if "mwh" in eenheid else 100.0 if ("ct" in eenheid or "c/" in eenheid) else 1.0
        rijen = []
        for sleutel in ("raw_today", "raw_tomorrow", "data", "prices", "prices_today", "prices_tomorrow",
                        "today", "tomorrow", "forecast", "prijzen"):
            waarde = attr.get(sleutel)
            if isinstance(waarde, list):
                rijen += [r for r in waarde if isinstance(r, dict)]
        def tijd(r, *sleutels):
            for k in sleutels:
                v = r.get(k)
                if isinstance(v, (int, float)):
                    return float(v)
                if isinstance(v, str) and v:
                    try:
                        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        pass
            return None
        nieuw = {}
        for r in rijen:
            t0 = tijd(r, "start", "start_time", "startsAt", "from", "time", "begin")
            if t0 is None:
                continue
            t1 = tijd(r, "end", "end_time", "endsAt", "till", "to")
            p = None
            for k in ("value", "price", "price_per_kwh", "price_eur_kwh", "total", "prijs", "price_ct_per_kwh"):
                if isinstance(r.get(k), (int, float)):
                    p = float(r[k]) / (100.0 if k == "price_ct_per_kwh" else deler)
                    break
            if p is None:
                continue
            duur = (t1 - t0) if t1 and t1 > t0 else 3600
            for q in range(int(t0), int(t0 + duur), KWARTIER):
                nieuw[kwartier_start(q)] = p
        if not nieuw:
            raise ValueError("geen prijslijst gevonden in de attributen van de sensor")
        with self.lock:
            self.epex.update(nieuw)
        self.fout = None
        self.laatst_opgehaald = time.time()
        return len(nieuw)

    def epex_op(self, ts):
        with self.lock:
            return self.epex.get(kwartier_start(ts))

    def reeks(self, van, tot):
        with self.lock:
            return sorted((k, v) for k, v in self.epex.items() if van <= k < tot)


# ---------------------------------------------------------------------------
#  Regelaar
# ---------------------------------------------------------------------------
class Regelaar(analyse.AnalyseMixin, planner.SamenMixin, waakhond.WaakhondMixin, nacht.NachtMixin, lamp.LampMixin,
               zonalarm.ZonAlarmMixin, factuur.FactuurMixin, jaarkost.JaarkostMixin, piek.PiekMixin,
               insteken.InstekenMixin, toestellen.ToestelMixin):
    VERBONDEN_JA = VERBONDEN_JA
    vertrek_om = staticmethod(volgende_vertrek)
    vertrek_van = staticmethod(volgende_vertrek_wagen)

    def __init__(self, cfg, settings_bestand, state_bestand, db, ha, prijzen):
        self.cfg = cfg
        self.settings_bestand = settings_bestand
        self.settings = settings_bestand.laden()
        if not self.settings.get("voertuigen") and self.settings.get("lp_entiteit_auto_soc"):
            auto = dict(AUTO_STANDAARD, id="auto1", soc_entiteit=self.settings["lp_entiteit_auto_soc"],
                        capaciteit_kwh=self.settings.get("auto_capaciteit_kwh", 60.0),
                        min_soc=self.settings.get("lp_min_soc", 20), max_soc=self.settings.get("lp_max_soc", 100))
            self.settings["voertuigen"] = [auto]
            self.settings["actief_voertuig"] = "auto1"
            settings_bestand.bewaren(self.settings)
        self.auto_automatisch = None  # wagen die zichzelf als verbonden meldt
        self.state_bestand = state_bestand
        self.db = db
        self.ha = ha
        self.prijzen = prijzen
        self.lock = threading.RLock()

        # Metingen
        self.net_w = None
        self.batt_w = None
        self.soc = None
        self.lp_w = None
        self.lp_verbonden = None
        self.laatst_ok = 0.0
        self.fout = None
        self.ha_bereikbaar = False

        # Kwartier
        self.q_start = kwartier_start(time.time())
        self.q_wh = 0.0
        self.vorige_t = None
        self.vorige_afname = 0.0

        # Batterij
        self.batt_limiet_huidig = None
        self.batt_laatst_geschreven = 0.0
        self.batt_vrijgegeven = False
        self.ontlaad_geblokkeerd = False
        self.ontlaad_max = None
        self.netladen_actief = False
        self.netladen_vermogen = 0
        self.netladen_laatst = 0.0
        self.batterij_device = None
        self.verkopen_laatst = 0.0
        self.bat_laad_reden = ""           # waarom netladen (voor het logboek)
        self.bat_laad_plan = None          # {"kwh", "tot"}: hoeveel netladen met 'slim' echt laadt
        self.bat_voorstel = None           # laden zou lonen, maar boven de maximumprijs (zie _bat_voorstel_melden)
        self.bat_kalibratie = None         # Huawei batterijcontrole (SOH-kalibratie): None, "vereist" of "bezig"
        self.soh_entiteit = None
        self._soh_zoek_t = 0.0
        self._soh_lees_t = 0.0
        self._voorstel_gemeld = None
        self.gedwongen_stop_fout = 0.0     # laatste mislukte stop (opnieuw proberen na 60 s)
        self.gedwongen_opgeruimd = False   # bij de start één keer een oude opdracht op de omvormer stoppen
        self.stoppen = False               # SIGTERM ontvangen: niets nieuws meer starten

        # Laadpaal
        self.lp_doel_w = 0
        self.lp_ingesteld_a = None
        self.lp_aan = None
        self.lp_laatst_geschreven = 0.0
        self.lp_reden = "—"
        self.lp_netladen = False
        self.zon_boven_sinds = None
        self.zon_onder_sinds = None
        self.plan_geladen_wh = 0.0
        self.plan_kwartieren = []

        # Fasen
        self.fasen_actief = int(self.settings.get("lp_fasen", 3))
        self.fase_wissel_tot = 0.0
        self.fase_laatste_wissel = 0.0
        self.fase_laag_sinds = None
        self.fase_hoog_sinds = None
        self.fasen_gelezen = False

        # Auto en zon
        self.auto_soc = None
        self.pv_w = None
        self.pv_leeg = False  # sensor van de panelen geeft geen waarde (pv_w is dan 0)
        self.net_bron = None
        self.gas_m3 = None
        self.ontlaad_reden = ""
        self.spaar_info = {"blokkeren": False, "uitleg": "", "dure": []}
        self.neg_nu = False
        self.neg_sinds = None
        self.neg_gemeld = 0.0      # laatste moment met een negatieve prijs waarvan de melding "weer normaal" nog moet komen
        self.omvormer_beperkt = False
        self.omvormer_device = None
        self.omvormer_oud = None
        self.auto_plan_klaar = None
        if any(d in GEEN_GSM for d in self.settings.get("notify_services") or []):
            self.settings["notify_services"] = [d for d in self.settings["notify_services"] if d not in GEEN_GSM]
            self.settings_bestand.bewaren(self.settings)
        if self.settings.get("notify_service") and not self.settings.get("notify_services"):
            self.settings["notify_services"] = [self.settings["notify_service"]]
            self.settings_bestand.bewaren(self.settings)
        self.netladen_max_w = None
        self.contract_id = None
        self.contract_herinnerd = None
        self.addon_slug = "local_capaciteit"
        self.netladen_entiteit = None
        self.verkopen_actief = False
        self.plan_zon_kwh = 0.0
        self.laaddoel_gezet = {}
        self.voorverwarmd = {}
        self.co2_g = None
        self.ha.bij_droog = self._droog_melden
        self._droog_laatst = {}
        self.net_afwijking_sinds = None
        self.net_vergelijk_t = 0.0
        self.net_reserve_w = None
        self.net_probleem = ""
        self.mqtt = None
        self.logo_url = None       # /local/kwartiermeester/logo.png als het logo in Home Assistant staat
        self.logo_info = ""
        self.mqtt_info = None
        self.mqtt_laatst = 0.0
        self._mqtt_oude_weg = False
        self.apc_sensor = None          # sensor.*_active_power_control_mode (Huawei Solar)
        self.apc_stand = None
        self.omvormer_gewijzigd_t = None
        self.omvormer_pogingen = 0
        self._apc_gelezen = 0.0
        self.plan_info = None
        self.ha_laatst_gepubliceerd = 0.0
        self.helper_laatst = None
        self.modus_gepusht = None
        self._maandpiek_cache = (0.0, None, 0)
        self._huis_cache = (0.0, None)
        self.toestel_w = {}
        self.meet_w = {}
        self.airco = {}
        self.airco_info = {}
        self.zon_vandaag_rest = None
        self.zon_morgen = None

        # Kosten
        self.kosten = None  # {"dag": ..., velden...}
        self.kosten_laatst_bewaard = 0.0
        self.dag_gem_cache = (None, None)

        # Grootverbruikers
        self.vb_toestand = {}  # id -> {"aan", "sinds", "reden", "piek_tot", "door_ons", "w"}

        # Overig
        self.rapport_gestuurd = None
        self.over_sinds = None
        self.gewaarschuwd_q = None
        self.gebeurtenissen = deque(maxlen=60)
        try:  # de laatste gebeurtenissen van vóór een herstart terugzetten
            for g in reversed(self.db.gebeurtenissen(time.time() - LOGBOEK_DAGEN * 86400, limiet=60)):
                self.gebeurtenissen.appendleft(g)
        except Exception as e:  # noqa: BLE001
            log.info("Gebeurtenissen inlezen: %s", e)
        self.ent = {k: cfg.get(k) or "" for k in ENTITEIT_PATRONEN}
        for k in ("entiteit_batterij_max_laden", "entiteit_batterij_max_ontladen"):
            if self.ent[k] and not self.ent[k].startswith("number."):
                log.warning("%s moet een number-entiteit zijn, niet %s – ik zoek zelf", k, self.ent[k])
                self.ent[k] = ""
        lokaal = getattr(ha, "lokaal", None)
        if lokaal:  # lokale Huawei-koppeling: lege velden meteen daarop zetten
            for k, ent in lokaal.STANDAARD.items():
                if not self.ent.get(k):
                    self.ent[k] = ent
            if not self.settings.get("entiteit_pv"):
                self.settings["entiteit_pv"] = lokaal.STANDAARD_PV
        self.ent_auto = {k: not self.ent[k] for k in ENTITEIT_PATRONEN}
        self.laatst_gedetecteerd = 0.0
        self.schrijven_ok = None
        self.meld_opties = []
        self.entiteit_opties = {"number": [], "switch": [], "sensor": [], "binary_sensor": []}
        self.lan_ip = None
        self.host_poort = cfg.get("poort", 8095)
        self.zoek_rapport = None

        self._samen_init()
        self._analyse_init()
        self._factuur_init()
        self._jaarkost_init()
        self._waak_init()
        self._nacht_init()
        self._insteken_init()
        self._lamp_init()
        self._zonalarm_init()
        self._piek_init()
        self._toestel_init()
        self._herstel_state()

    # ------------------------------------------------------------------ hulp
    @staticmethod
    def gebeurtenis_soort(tekst):
        t = tekst.lower()
        if t.startswith("piekuitleg"):
            return "piek"
        if t.startswith("via dashboard") or t.startswith("via home assistant") or "instellingen" in t:
            return "instelling"
        if "test" in t and ("zou" in t or "testmodus" in t):
            return "test"
        if "airco" in t:
            return "airco"
        if "batterij" in t or "netladen" in t or "verkoop" in t:
            return "batterij"
        if "laadpaal" in t or "laden" in t and "auto" in t or "fase" in t or "wagen" in t or "sessie" in t:
            return "laadpaal"
        if "piek" in t or re.search(r"\bkwartier(en)?\b", t):  # niet "kwartiermeester"
            return "piek"
        return "algemeen"

    def gebeurtenis(self, tekst):
        log.info(tekst)
        nu = time.time()
        soort = self.gebeurtenis_soort(tekst)
        self.gebeurtenissen.appendleft({"ts": nu, "tekst": tekst, "soort": soort})
        db = getattr(self, "db", None)
        if db is not None:  # bewaard (90 dagen), ook over een herstart heen
            try:
                db.gebeurtenis_opslaan(nu, soort, tekst)
                if nu - getattr(self, "_log_opgeruimd", 0) > 24 * 3600:
                    self._log_opgeruimd = nu
                    db.gebeurtenissen_opruimen(nu - LOGBOEK_DAGEN * 86400)
            except Exception as e:  # noqa: BLE001
                log.debug("Gebeurtenis bewaren mislukt: %s", e)

    def _herstel_state(self):
        st = self.state_bestand.laden()
        nu = time.time()
        if st.get("q_start") == kwartier_start(nu) and nu - st.get("t", 0) < 120:
            self.q_wh = float(st.get("q_wh", 0))
        self.plan_geladen_wh = float(st.get("plan_geladen_wh", 0))
        self.netladen_actief = bool(st.get("netladen_actief", False))
        self.verkopen_actief = bool(st.get("verkopen_actief", False))
        self.ontlaad_geblokkeerd = bool(st.get("ontlaad_geblokkeerd", False))
        self._spaar_bezig = bool(st.get("spaar_bezig", False))
        self.rapport_gestuurd = st.get("rapport_gestuurd")
        # Stond de omvormer nog op 'geen teruglevering' (bv. na een crash)? Dan zet de eerste stap hem terug.
        self.omvormer_beperkt = bool(st.get("omvormer_beperkt", False))
        self.omvormer_oud = st.get("omvormer_oud")
        self.netladen_onderbroken = st.get("netladen_onderbroken")
        self.zon_meldingen = st.get("zon_meldingen") or {}
        self.sessie = st.get("sessie")
        self.verbruik_metingen = st.get("verbruik_metingen") or {}
        self.airco = st.get("airco") or {}  # id → basis/geschreven/reden/sinds (slim sturen)
        self._analyse_herstel(st.get("analyse"))
        self._waak_herstel(st.get("waak"))
        self._nacht_herstel(st.get("nacht"))
        self._insteken_herstel(st.get("insteken"))
        self._lamp_herstel(st.get("lamp"))
        self.neg_gemeld = float(st.get("neg_gemeld") or 0)
        self._zonalarm_herstel(st.get("zonalarm"))
        self._piek_herstel(st.get("piek"))
        self._toestel_herstel(st.get("batt_stroom_eur"))
        if st.get("fasen_actief") in (1, 3):
            self.fasen_actief = st["fasen_actief"]

    def _bewaar_state(self):
        try:
            self.state_bestand.bewaren({
                "q_start": self.q_start, "q_wh": self.q_wh, "t": time.time(),
                "plan_geladen_wh": self.plan_geladen_wh,
                "netladen_actief": self.netladen_actief,
                "verkopen_actief": self.verkopen_actief,
                "ontlaad_geblokkeerd": self.ontlaad_geblokkeerd,
                "spaar_bezig": getattr(self, "_spaar_bezig", False),
                "rapport_gestuurd": self.rapport_gestuurd,
                "fasen_actief": self.fasen_actief,
                "omvormer_beperkt": self.omvormer_beperkt, "omvormer_oud": self.omvormer_oud,
                "netladen_onderbroken": self.netladen_onderbroken,
                "zon_meldingen": self.zon_meldingen,
                "sessie": self.sessie, "verbruik_metingen": self.verbruik_metingen,
                "analyse": self._analyse_state(),
                "waak": self._waak_state(),
                "airco": self.airco,
                "nacht": self.nacht,
                "insteken": self.insteken,
                "lamp": self.lamp_gestuurd,
                "neg_gemeld": self.neg_gemeld,
                "zonalarm": self._zonalarm_state(),
                "piek": self._pk,
                "batt_stroom_eur": self.batt_stroom_eur,
            })
        except OSError as e:
            log.warning("State bewaren mislukt: %s", e)

    def verbonden(self):
        return time.time() - self.laatst_ok < 30

    def allin(self, epex):
        s = self.settings
        if epex is None:
            return None
        return (epex * s["prijs_vermenigvuldiger"] + s["prijs_opslag"]) * (1 + s["prijs_btw"] / 100)

    def actief_contract(self, nu=None):
        """Het contract dat op deze dag loopt: het laatste met een startdatum ≤ vandaag."""
        lijst = self.settings.get("contracten") or []
        dag = lokale_tijd(nu or time.time(), "%Y-%m-%d")
        lopend = [c for c in lijst if (c["start"] or "0000") <= dag]
        return lopend[-1] if lopend else (lijst[0] if lijst else None)

    def _contract_toepassen(self, nu, melden=True):
        """Neemt de prijsformule van het lopende contract over (ook bij een overstap op een nieuwe datum)."""
        s = self.settings
        if not s.get("contracten"):
            # eerste keer: het huidige contract aanmaken uit de bestaande instellingen
            s["contracten"] = self._contracten_normaliseren([{**{k: s.get(k, v) for k, v in CONTRACT_STANDAARD.items()},
                                                             "naam": "Mijn huidige contract"}])
            self.settings_bestand.bewaren(s)
        c = self.actief_contract(nu)
        if not c:
            return
        veranderd = False
        for k in list(CONTRACT_GETALLEN) + ["inj_actief"]:
            if k == "vaste_kost":
                continue
            if s.get(k) != c[k]:
                s[k] = c[k]
                veranderd = True
        if veranderd:
            self.settings_bestand.bewaren(s)
            self._bat_cache = None
        if c["id"] != getattr(self, "contract_id", None):
            vorige = getattr(self, "contract_id", None)
            self.contract_id = c["id"]
            if vorige and melden:
                tekst = f"Vanaf vandaag rekent Kwartiermeester met {c['naam']}" + (f" van {c['leverancier']}" if c["leverancier"] else "") + "."
                self.gebeurtenis("Nieuw energiecontract: " + c["naam"])
                self.melding("contract", "📄 Nieuw energiecontract", tekst, wacht_s=3600)
        # herinnering: contract loopt binnen 30 dagen af en er staat nog geen nieuw klaar
        if c.get("einde") and melden:
            try:
                dagen = (datetime.strptime(c["einde"], "%Y-%m-%d").timestamp() - nu) / 86400
            except ValueError:
                dagen = 999
            volgende = [x for x in s["contracten"] if (x["start"] or "") > (c["start"] or "")]
            if 0 <= dagen <= 30 and not volgende and self.contract_herinnerd != c["id"] + lokale_tijd(nu, "%Y-%W"):
                self.contract_herinnerd = c["id"] + lokale_tijd(nu, "%Y-%W")
                self.melding("contract", "📄 Contract loopt af",
                             f"{c['naam']} loopt af op {datetime.strptime(c['einde'], '%Y-%m-%d').strftime('%d/%m/%Y')}. "
                             "Voeg je nieuwe contract toe bij Instellingen → Prijzen, dan rekent Kwartiermeester vanaf die dag juist.",
                             wacht_s=6 * 86400)

    def cap_tarief_voor(self, jaar):
        """Capaciteitstarief van een jaar: uit de tarieflijst van het netgebied, anders wat zelf ingevuld is."""
        return tarieven.cap_tarief(self.settings.get("netgebied"), jaar) or self.settings.get("cap_tarief") or 0.0

    def _netgebied_toepassen(self, nu):
        """Met een gekozen netgebied volgt het capaciteitstarief vanzelf het lopende jaar."""
        s = self.settings
        tarief = tarieven.cap_tarief(s.get("netgebied"), lokale_tijd(nu, "%Y"))
        if tarief and s.get("cap_tarief") != tarief:
            s["cap_tarief"] = tarief
            self.settings_bestand.bewaren(s)
            self.gebeurtenis(f"Capaciteitstarief {lokale_tijd(nu, '%Y')}: € {tarief:.2f} per kW per jaar".replace(".", ","))

    def nettarief_voorstel(self):
        """Wat verandert er per kWh op 1 januari van het nieuwste gekende jaar, en wat wordt de opslag dan?"""
        gebied, jaar = self.settings.get("netgebied"), max(tarieven.NETTARIEVEN)
        verschil = tarieven.verschil_kwh(gebied, jaar)
        if not verschil:
            return None
        start = f"{jaar}-01-01"
        lijst = self.settings.get("contracten") or []
        oud = [c for c in lijst if (c["start"] or "0000") < start]
        if not oud:
            return None
        c = oud[-1]
        return {"jaar": jaar, "start": start, "netgebied": tarieven.NETGEBIEDEN[gebied],
                "cap_oud": tarieven.cap_tarief(gebied, jaar - 1), "cap_nieuw": tarieven.cap_tarief(gebied, jaar),
                "net": verschil[0], "accijns": verschil[1], "contract": c["naam"], "contract_id": c["id"],
                "opslag_oud": c["prijs_opslag"], "opslag_nieuw": round(c["prijs_opslag"] + sum(verschil), 5),
                "gedaan": any(x["start"] == start for x in lijst)}

    def nettarief_overnemen(self):
        """Zet een kopie van het contract klaar die op 1 januari start met de nieuwe opslag; het oude blijft staan."""
        with self.lock:
            v = self.nettarief_voorstel()
            if not v:
                raise ValueError("Kies eerst je netgebied.")
            if v["gedaan"]:
                raise ValueError("Er staat al een contract klaar dat op 1 januari start.")
            lijst = [dict(c) for c in self.settings["contracten"]]
            c = next(x for x in lijst if x["id"] == v["contract_id"])
            lijst.append({**c, "id": f"tarief{v['jaar']}", "naam": f"{c['naam'][:40]} {v['jaar']}", "start": v["start"],
                          "prijs_opslag": v["opslag_nieuw"]})
            self.instellingen_bijwerken({"contracten": lijst})
            self.gebeurtenis(f"Tarieven {v['jaar']} overgenomen: opslag {v['opslag_oud']} → {v['opslag_nieuw']} €/kWh vanaf 1 januari")
            return {"ok": True}

    def injprijs(self, epex):
        """Wat je krijgt per kWh teruglevering (€/kWh)."""
        s = self.settings
        if not s.get("inj_actief"):
            return s.get("inj_vast", 0.0)
        if epex is None:
            return None
        return epex * s["inj_factor"] - s["inj_kost"]

    def injprijs_nu(self, nu=None):
        nu = nu or time.time()
        return self.injprijs(self.prijzen.epex_op(nu))

    def prijs_nu(self, nu=None):
        return self.allin(self.prijzen.epex_op(nu or time.time()))

    def fase_wissel_mogelijk(self):
        return bool(self.settings.get("lp_entiteit_fasen"))

    def lp_w_per_a(self, fasen=None):
        if fasen is None:
            fasen = self.fasen_actief if self.fase_wissel_mogelijk() else int(self.settings["lp_fasen"])
        if fasen == 3 and str(self.settings.get("netsoort")) == "230":
            return round(SPANNING * 3 ** 0.5)  # 3×230 V zonder neutraal: ± 398 W per A
        return SPANNING * fasen

    def lp_min_w(self):
        return self.settings["lp_min_a"] * self.lp_w_per_a(1 if self.fase_wissel_mogelijk() else None)

    def lp_max_w(self):
        return self.settings["lp_max_a"] * self.lp_w_per_a(3 if self.fase_wissel_mogelijk() else None)

    def lp_gekoppeld(self):
        return bool(self.settings.get("lp_entiteit_stroom"))

    # ------------------------------------------------------- detectie
    def detecteren(self, forceer=False):
        nu = time.time()
        if not forceer and nu - self.laatst_gedetecteerd < 120:
            return
        self.laatst_gedetecteerd = nu
        try:
            toestanden = self.ha.alle_toestanden()
            self.ha_bereikbaar = True
        except Exception as e:  # noqa: BLE001
            self.ha_bereikbaar = False
            self.fout = f"Home Assistant niet bereikbaar: {e}"
            return
        per_id = {t["entity_id"]: t for t in toestanden}
        ids = sorted(per_id)
        for sleutel, patroon in ENTITEIT_PATRONEN.items():
            if not self.ent_auto[sleutel] or self.ent[sleutel]:
                continue
            kandidaten = [i for i in ids if re.match(patroon, i)]
            kandidaten.sort(key=lambda i: (per_id[i]["state"] in ("unavailable", "unknown"), len(i)))
            if kandidaten:
                self.ent[sleutel] = kandidaten[0]
                self.gebeurtenis(f"Gevonden: {kandidaten[0]}")
        # Huawei: 'Maximum laadvermogen van stroomnet' – laden van het net gaat via de omvormer (AC) en is
        # daardoor vaak lager begrensd (bv. 3000 W) dan laden met zon (DC, rechtstreeks naar de batterij).
        netlaad = sorted(i for i in ids if re.match(
            r"^number\.\w*(laadvermogen_van_(het_)?(stroom)?net|grid_charg\w*power|charg\w*power_from_grid|power_from_grid)", i))
        self.netladen_max_w = None
        if netlaad:
            attr = per_id[netlaad[0]].get("attributes") or {}
            try:
                self.netladen_max_w = int(min(float(attr.get("max", 0)) or 1e9, float(per_id[netlaad[0]]["state"])))
            except (TypeError, ValueError):
                try:
                    self.netladen_max_w = int(float(attr.get("max")))
                except (TypeError, ValueError):
                    pass
            self.netladen_entiteit = netlaad[0]
        apc = sorted(i for i in ids if re.match(r"^sensor\.\w*active_power_control(_mode)?$", i))
        self.apc_sensor = apc[0] if apc else None
        nummer = self.ent.get("entiteit_batterij_max_laden")
        if nummer and nummer in per_id:
            self.schrijven_ok = True
            maxi = (per_id[nummer].get("attributes") or {}).get("max")
            if maxi and not self.settings.get("batterij_max_handmatig"):
                maxi = int(float(maxi))
                if maxi != self.settings["batterij_max_w"]:
                    self.settings["batterij_max_w"] = maxi
                    self.settings_bestand.bewaren(self.settings)
        else:
            self.schrijven_ok = False
        ontl = self.ent.get("entiteit_batterij_max_ontladen")
        if ontl and ontl in per_id:
            maxi = (per_id[ontl].get("attributes") or {}).get("max")
            self.ontlaad_max = int(float(maxi)) if maxi else 5000
        # Keuzelijsten voor het koppelen van de laadpaal
        opties = {"number": [], "switch": [], "sensor": [], "binary_sensor": [], "select": [], "climate": [], "button": [],
                  "weather": [], "light": []}
        for i in ids:
            dom = i.split(".", 1)[0]
            if dom in opties:
                attr = per_id[i].get("attributes") or {}
                naam = attr.get("friendly_name") or i
                naam = naam if isinstance(naam, str) else i
                eenheid = attr.get("unit_of_measurement")
                eenheid = eenheid if isinstance(eenheid, str) else ""  # sommige integraties zetten hier iets vreemds
                if dom == "sensor" and eenheid not in ("W", "kW", "%", "kWh", "Wh", "m³", "m3", "km", "mi", "°C") and "/kwh" not in eenheid.lower() \
                        and "/mwh" not in eenheid.lower() and not re.search(
                        r"(_status|_state|_toestand|_plug|_connector|_cable|_kabel)$", i):
                    continue
                item = {"id": i, "naam": naam, "eenheid": eenheid}
                if dom == "select":
                    item["opties"] = attr.get("options") or []
                if dom == "light":
                    item["kleur"] = bool({"hs", "rgb", "rgbw", "rgbww", "xy"} & set(attr.get("supported_color_modes") or []))
                opties[dom].append(item)
        self.entiteit_opties = opties
        if not self.batterij_device and self.ent.get("entiteit_batterij"):
            try:
                dev = self.ha.template("{{ device_id('%s') }}" % self.ent["entiteit_batterij"])
                if dev and dev != "None":
                    self.batterij_device = dev
            except Exception as e:  # noqa: BLE001
                log.info("Device-id batterij niet gevonden: %s", e)
        try:
            self.meld_opties = self.ha.meld_diensten()
        except Exception:  # noqa: BLE001
            pass

    def _droog_melden(self, tekst):
        nu = time.time()
        if nu - self._droog_laatst.get(tekst, 0) >= 300:
            self._droog_laatst[tekst] = nu
            self.gebeurtenis("🧪 TEST – zou sturen: " + tekst)

    # ------------------------------------------------------- metingen
    def _net_meten(self):
        """Netvermogen in W (+ = afname, − = injectie).
        Eerst de aparte afname/injectie-sensoren (bv. Niko Home Control), anders de netmeter als reserve."""
        s, c = self.settings, self.cfg
        if s.get("entiteit_net_afname"):
            try:
                st_a = self.ha.toestand(s["entiteit_net_afname"])
                afname = max(self._w_uit(st_a), 0.0)
                injectie = max(self.ha.vermogen_w(s["entiteit_net_injectie"]), 0.0) if s.get("entiteit_net_injectie") else 0.0
                net = afname - injectie
                probleem = self._net_controleren(net, st_a)
                if probleem:
                    raise RuntimeError(probleem)
                if self.net_bron == "reserve":
                    log.info("Afname/injectie-sensoren werken weer")
                    self.gebeurtenis("Netmeting: weer via afname/injectie-sensoren")
                self.net_bron = "hoofd"
                self.net_probleem = ""
                return net
            except Exception as e:  # noqa: BLE001
                if self.net_bron != "reserve":
                    log.warning("Afname/injectie-sensoren niet bruikbaar (%s) – netmeter als reserve", e)
                    self.gebeurtenis(f"Netmeting via reserve: {e}")
                    if self.ent["entiteit_net"]:
                        self.melding("problemen", "⚠️ Netmeting via reserve",
                                     f"De afname/injectie-sensoren zijn niet bruikbaar ({e}). Kwartiermeester gebruikt nu "
                                     f"{self.ent['entiteit_net']}.", wacht_s=6 * 3600)
                self.net_probleem = str(e)
                if not self.ent["entiteit_net"]:
                    raise
        if not self.ent["entiteit_net"]:
            raise RuntimeError("netmeter niet gevonden")
        net = self.ha.vermogen_w(self.ent["entiteit_net"])
        self.net_bron = "reserve" if s.get("entiteit_net_afname") else "netmeter"
        return -net if c["net_omkeren"] else net

    @staticmethod
    def _w_uit(st):
        waarde = float(st["state"])
        if (st.get("attributes") or {}).get("unit_of_measurement") == "kW":
            waarde *= 1000
        return waarde

    def _net_controleren(self, net, st):
        """Geeft een reden terug als de hoofdsensor niet te vertrouwen is (bevroren of wijkt sterk af)."""
        s, nu = self.settings, time.time()
        if not s.get("net_controle", True) or not self.ent.get("entiteit_net"):
            return ""
        # 2. afwijking met de netmeter (HomeWizard), elke 15 s vergeleken
        if nu - self.net_vergelijk_t >= 15:
            self.net_vergelijk_t = nu
            try:
                r = self.ha.vermogen_w(self.ent["entiteit_net"])
                self.net_reserve_w = -r if self.cfg["net_omkeren"] else r
            except Exception:  # noqa: BLE001
                self.net_reserve_w = None
        # 1. bevroren: al minuten geen nieuwe meting. Sommige sensoren (Niko) melden alleen bij een
        # verandering, bv. afname die urenlang 0 W blijft terwijl de zon levert. Dus alleen als de
        # netmeter iets anders zegt (of er geen netmeter-waarde is).
        tijd = st.get("last_reported") or st.get("last_updated")
        if tijd:
            try:
                oud = nu - datetime.fromisoformat(tijd.replace("Z", "+00:00")).timestamp()
                if oud > 300 and (self.net_reserve_w is None or abs(net - self.net_reserve_w) > 500):
                    return f"geen nieuwe meting sinds {int(oud // 60)} min"
            except ValueError:
                pass
        if self.net_reserve_w is None:
            return ""
        if abs(net - self.net_reserve_w) > s.get("net_max_afwijking_w", 1500):
            self.net_afwijking_sinds = self.net_afwijking_sinds or nu
            if nu - self.net_afwijking_sinds >= 90:
                return (f"wijkt {w_tekst(abs(net - self.net_reserve_w))} af van de netmeter "
                        f"(hoofd {w_tekst(net)}, netmeter {w_tekst(self.net_reserve_w)})")
        else:
            self.net_afwijking_sinds = None
        return ""

    def net_sensoren(self):
        s = self.settings
        if s.get("entiteit_net_afname"):
            hoofd = s["entiteit_net_afname"] + (" − " + s["entiteit_net_injectie"] if s.get("entiteit_net_injectie") else "")
            if self.net_bron == "reserve":
                return f"reserve {self.ent['entiteit_net']} ({hoofd}: {self.net_probleem or 'niet leesbaar'})"
            return hoofd
        return self.ent["entiteit_net"] or ""

    def _meten(self):
        c, s = self.cfg, self.settings
        self.net_w = self._net_meten()
        self.laatst_ok = time.time()
        self.fout = None
        try:
            b = self.ha.vermogen_w(self.ent["entiteit_batterij"]) if self.ent["entiteit_batterij"] else None
            self.batt_w = None if b is None else (-b if c["batterij_omkeren"] else b)
        except Exception:  # noqa: BLE001
            self.batt_w = None
        try:
            self.soc = self.ha.getal(self.ent["entiteit_batterij_soc"]) if self.ent["entiteit_batterij_soc"] else None
        except Exception:  # noqa: BLE001
            self.soc = None
        # Laadpaal
        self.lp_w_fout = None
        if s.get("lp_entiteit_vermogen"):
            try:
                self.lp_w = max(self.ha.vermogen_w(s["lp_entiteit_vermogen"]), 0.0)
            except Exception as e:  # noqa: BLE001
                self.lp_w = None
                self.lp_w_fout = f"{s['lp_entiteit_vermogen']} niet leesbaar: {e}"
        else:
            self.lp_w = None
        pv = self._getal_of_none(s["entiteit_pv"]) if s.get("entiteit_pv") else None
        self.pv_leeg = pv is None
        self.pv_w = max(pv or 0.0, 0.0) if s.get("entiteit_pv") else None
        if s.get("entiteit_gas") and time.time() - getattr(self, "_gas_gelezen", 0) >= 120:
            self._gas_gelezen = time.time()
            try:
                st = self.ha.toestand(s["entiteit_gas"])
                self.gas_m3 = float(st["state"])
            except Exception:  # noqa: BLE001
                pass
        self._temp_lezen(time.time())
        self.toestel_w = {}
        for t in s.get("taken") or []:
            if t.get("vermogen_sensor"):
                w = self._getal_of_none(t["vermogen_sensor"])
                if w is not None:
                    self.toestel_w[t["id"]] = max(w, 0.0)
        self.meet_w = {}
        self.meet_geschat = set()
        for m in s.get("meetpunten") or []:
            w = self._getal_of_none(m.get("sensor"))
            if w is None and m.get("aan_entiteit") and m.get("schatting_w"):
                w = self._schatting_w(m)  # geen meter: schatting op basis van aan/uit (bv. een airco)
                if w is not None:
                    self.meet_geschat.add(m["id"])
            if w is not None:
                self.meet_w[m["id"]] = max(w, 0.0)
        self._voertuig_herkennen()
        wagen = self.voertuig()
        self.auto_soc = self._getal_of_none(wagen.get("soc_entiteit")) if wagen else None
        self.zon_vandaag_rest_ruw = self._kwh_of_none(s.get("zon_entiteit_vandaag_rest"))
        self.zon_morgen_ruw = self._kwh_of_none(s.get("zon_entiteit_morgen"))
        f = self.zon_factor()  # bijgesteld met wat je panelen echt opbrachten
        self.zon_vandaag_rest = None if self.zon_vandaag_rest_ruw is None else self.zon_vandaag_rest_ruw * f
        self.zon_morgen = None if self.zon_morgen_ruw is None else self.zon_morgen_ruw * f
        if s.get("lp_entiteit_fasen") and not self.fasen_gelezen:
            self._fasen_lezen()
        for v in s.get("verbruikers") or []:
            t = self.vb_toestand.setdefault(v["id"], {"aan": None, "sinds": 0.0, "reden": "",
                                                      "piek_tot": 0.0, "door_ons": False, "w": None})
            try:
                t["aan"] = str(self.ha.toestand(v["schakelaar"])["state"]).lower() == "on" if v["schakelaar"] else None
            except Exception:  # noqa: BLE001
                t["aan"] = None
            t["w"] = self._getal_of_none(v.get("vermogen_sensor"))
        self.lp_verbonden_fout = None
        self.lp_status_tekst = None
        if s.get("lp_entiteit_verbonden"):
            try:
                ruw = str(self.ha.toestand(s["lp_entiteit_verbonden"])["state"]).strip()
                self.lp_status_tekst = ruw
                st = ruw.lower()
                self.lp_verbonden = st not in NIET_VERBONDEN
            except Exception as e:  # noqa: BLE001
                self.lp_verbonden = None
                self.lp_verbonden_fout = f"{s['lp_entiteit_verbonden']} niet leesbaar: {e}"
        else:
            self.lp_verbonden = None

    def voertuig(self):
        """De wagen aan de laadpaal: automatisch herkend, anders de gekozen wagen."""
        lijst = self.settings.get("voertuigen") or []
        vid = self.auto_automatisch or self.settings.get("actief_voertuig")
        return next((v for v in lijst if v["id"] == vid), None)

    def _voertuig_herkennen(self):
        verbonden = []
        for v in self.settings.get("voertuigen") or []:
            if not v.get("verbonden_entiteit"):
                continue
            try:
                st = str(self.ha.toestand(v["verbonden_entiteit"])["state"]).strip().lower()
            except Exception:  # noqa: BLE001
                continue
            if st in VERBONDEN_JA:
                verbonden.append(v["id"])
        nieuw = verbonden[0] if len(verbonden) == 1 else None
        if nieuw and nieuw != self.auto_automatisch:
            naam = next(v["naam"] for v in self.settings["voertuigen"] if v["id"] == nieuw)
            self.gebeurtenis(f"{naam} herkend aan de laadpaal")
            self.melding("auto", "🔌 Wagen aangesloten", f"{naam} hangt aan de laadpaal.", wacht_s=600)
        self.auto_automatisch = nieuw

    def stroomverdeling(self):
        """Waar de stroom nu vandaan komt en naartoe gaat (W)."""
        if self.net_w is None:
            return None
        net, batt = self.net_w, self.batt_w or 0.0
        pv = self.pv_w if self.pv_w is not None else max(0.0, 0.0)
        lp = self._lp_vermogen_schatting()
        verbruik = max(pv + net - batt, 0.0)           # huis + auto, zonder de batterij
        laden, ontladen = max(batt, 0.0), max(-batt, 0.0)
        afname, injectie = max(net, 0.0), max(-net, 0.0)
        zon_huis = min(pv, verbruik)
        batt_huis = min(ontladen, verbruik - zon_huis)
        net_huis = max(verbruik - zon_huis - batt_huis, 0.0)
        zon_rest = max(pv - zon_huis, 0.0)
        zon_batt = min(zon_rest, laden)
        net_batt = max(laden - zon_batt, 0.0)
        return {
            "zon": round(pv), "net": round(net), "batterij": round(batt), "auto": round(lp),
            "verbruik": round(verbruik), "huis": round(max(verbruik - lp, 0)),
            "van": {"zon": round(zon_huis), "batterij": round(batt_huis), "net": round(net_huis)},
            "zon_naar": {"huis": round(zon_huis), "batterij": round(zon_batt), "net": round(injectie)},
            "net_naar_batterij": round(net_batt), "pv_bekend": self.pv_w is not None,
            "toestellen": self._toestellen_nu(),
        }

    def wagens_info(self, nu=None):
        """Per wagen: batterij %, bereik in km (sensor of schatting), kabel, en bereik bij 'vol'.
        Leest elke wagen hoogstens 1× per 30 s."""
        nu = nu or time.time()
        cache = getattr(self, "_wagens_cache", None)
        if cache and nu - cache[0] < 30:
            return cache[1]
        uit = {}
        for w in self.settings.get("voertuigen") or []:
            soc = self._getal_of_none(w.get("soc_entiteit")) if w.get("soc_entiteit") else None
            km_sensor = None
            if w.get("bereik_entiteit"):
                try:
                    st = self.ha.toestand(w["bereik_entiteit"])
                    km_sensor = float(st["state"])
                    if str((st.get("attributes") or {}).get("unit_of_measurement", "")).lower() == "mi":
                        km_sensor *= 1.609
                except Exception:  # noqa: BLE001
                    km_sensor = None
            verbruik = w.get("verbruik_gemeten") or w.get("verbruik_kwh_100km", 17)
            per_pct = w["capaciteit_kwh"] / 100 / max(verbruik, 1) * 100  # km per %
            if w.get("km_entiteit") and soc is not None:
                self._verbruik_meten(w, soc, self._getal_of_none(w["km_entiteit"]))
            if km_sensor is not None and soc and soc > 3:
                per_pct = km_sensor / soc  # wat de wagen zelf rekent (rijstijl, temperatuur)
            km = km_sensor if km_sensor is not None else (soc * per_pct if soc is not None else None)
            kabel = None
            if w.get("verbonden_entiteit"):
                try:
                    kabel = str(self.ha.toestand(w["verbonden_entiteit"]).get("state", "")).lower() in VERBONDEN_JA
                except Exception:  # noqa: BLE001
                    kabel = None
            uit[w["id"]] = {
                "soc": None if soc is None else round(soc, 1), "km": None if km is None else round(km),
                "km_bron": "wagen" if km_sensor is not None else "schatting",
                "km_per_pct": round(per_pct, 2), "km_vol": round(w["max_soc"] * per_pct),
                "km_min": round(w["min_soc"] * per_pct), "kabel": kabel,
                "verbruik": round(verbruik, 1), "verbruik_bron": "gemeten" if w.get("verbruik_gemeten") else "ingesteld",
            }
        self._wagens_cache = (nu, uit)
        return uit

    def _verbruik_meten(self, w, soc, km):
        """Echt verbruik (kWh/100 km) uit kilometerstand en batterij, over ritten zonder laden ertussen."""
        if km is None:
            return
        m = self.verbruik_metingen.get(w["id"])
        if not m or soc > m["soc"] + 1 or km < m["km"]:
            self.verbruik_metingen[w["id"]] = {"km": km, "soc": soc}  # (opnieuw) beginnen na laden
            return
        afstand = km - m["km"]
        if afstand < 50:
            return
        kwh = (m["soc"] - soc) / 100 * w["capaciteit_kwh"]
        self.verbruik_metingen[w["id"]] = {"km": km, "soc": soc}
        if kwh <= 0:
            return
        meting = kwh / afstand * 100
        if not 8 <= meting <= 40:
            return
        oud = w.get("verbruik_gemeten")
        nieuw = round(meting if not oud else 0.7 * oud + 0.3 * meting, 1)
        for v in self.settings.get("voertuigen") or []:
            if v["id"] == w["id"]:
                v["verbruik_gemeten"] = nieuw
        self.settings_bestand.bewaren(self.settings)
        self.gebeurtenis(f"{w['naam']}: verbruik gemeten {meting:.1f} kWh/100 km over {afstand:.0f} km (gemiddeld nu {nieuw})")

    # ------------------------------------------------------- laadsessies
    def _sessie_bijwerken(self, nu):
        """Een sessie loopt zolang de auto verbonden is (of, zonder sensor, tot 30 min zonder laden)."""
        lp = self._lp_vermogen_schatting()
        heeft_sensor = self.lp_verbonden is not None
        bezig = self.lp_verbonden is True if heeft_sensor else lp > 100
        sessie = self.sessie
        if bezig and not sessie:
            wagen = self.voertuig()
            self.sessie = sessie = {"start": int(nu), "einde": int(nu), "wagen_id": wagen["id"] if wagen else "",
                                    "wagen": wagen["naam"] if wagen else "Auto", "kwh": 0.0, "kwh_zon": 0.0,
                                    "kost": 0.0, "soc_start": self.auto_soc, "soc_einde": self.auto_soc, "laatst_laden": nu}
        if not sessie:
            return
        if bezig:
            sessie["einde"] = int(nu)
            if lp > 100:
                sessie["laatst_laden"] = nu
            if self.auto_soc is not None:
                sessie["soc_einde"] = self.auto_soc
                if sessie.get("soc_start") is None:
                    sessie["soc_start"] = self.auto_soc
            if nu - sessie["start"] < 900:  # wagen pas na een paar minuten zeker herkend
                wagen = self.voertuig()
                if wagen:
                    sessie["wagen_id"], sessie["wagen"] = wagen["id"], wagen["naam"]
        klaar = (heeft_sensor and self.lp_verbonden is False) or (not heeft_sensor and nu - sessie["laatst_laden"] > 1800)
        if klaar:
            if sessie["kwh"] >= 0.1:
                sessie = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in sessie.items() if k != "laatst_laden"}
                self.db.sessie_opslaan(sessie)
                self.gebeurtenis(f"Laadsessie {sessie['wagen']}: {sessie['kwh']:.1f} kWh, € {sessie['kost']:.2f}".replace(".", ",", 1))
            self.sessie = None

    def sessies_overzicht(self):
        with self.lock:
            lijst = self.db.sessies(time.time() - 400 * 86400)
            if self.sessie and self.sessie["kwh"] >= 0.05:
                lijst.append({**{k: v for k, v in self.sessie.items() if k != "laatst_laden"}, "bezig": True})
        maanden = {}
        for x in lijst:
            m = lokale_tijd(x["start"], "%Y-%m")
            r = maanden.setdefault((m, x["wagen"]), {"maand": m, "wagen": x["wagen"], "sessies": 0, "kwh": 0.0, "kwh_zon": 0.0, "kost": 0.0})
            r["sessies"] += 1
            for k in ("kwh", "kwh_zon", "kost"):
                r[k] += x.get(k, 0.0)
        return {"sessies": list(reversed(lijst))[:50], "rijden": self.rijkost(lijst),
                "maanden": sorted(({k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items()} for r in maanden.values()),
                                  key=lambda r: (r["maand"], r["wagen"]), reverse=True)}

    def rijkost(self, sessies, nu=None):
        """Per wagen wat 100 km rijden op thuis geladen stroom kost, over 30 dagen en over een jaar: gemengd zoals
        echt geladen, en apart op alleen netstroom en alleen eigen stroom (zon en thuisbatterij).
        Eigen stroom kost niets, maar je loopt er de vergoeding voor teruglevering door mis ('gemist')."""
        nu = nu or time.time()
        with self.lock:
            wagens = [dict(w) for w in self.settings.get("voertuigen") or []]
            dagen = self.db.kosten_dagen(lokale_tijd(nu - 366 * 86400, "%Y-%m-%d"))
        inj = {d["dag"]: (d.get("injectie_eur") or 0.0, d.get("injectie_kwh") or 0.0) for d in dagen}
        inj_kwh = sum(k for _, k in inj.values())
        inj_gem = sum(e for e, _ in inj.values()) / inj_kwh if inj_kwh > 0.5 else 0.0

        def inj_prijs(ts):  # gemiddelde vergoeding van die dag; ging er die dag niets terug, dan van het hele jaar
            eur, kwh = inj.get(lokale_tijd(ts, "%Y-%m-%d"), (0.0, 0.0))
            return eur / kwh if kwh > 0.5 else inj_gem

        ids, uit = {w["id"] for w in wagens}, []
        for w in wagens:
            # op id; sessies van een verwijderde en opnieuw toegevoegde wagen tellen mee op naam
            eigen = [x for x in sessies if x.get("wagen_id") == w["id"]
                     or (x.get("wagen_id") not in ids and x.get("wagen") == w["naam"])]
            eigen = [x for x in eigen if x["start"] >= nu - 365 * 86400]
            verbruik = w.get("verbruik_gemeten") or w.get("verbruik_kwh_100km") or 17.0
            # Laadverlies: wat de laadpaal gaf tegenover wat er volgens het batterij-% bij kwam
            geladen = erin = 0.0
            for x in eigen:
                if x.get("soc_start") is not None and x.get("soc_einde") is not None \
                        and x["soc_einde"] - x["soc_start"] >= 10 and not x.get("bezig"):
                    geladen += x.get("kwh", 0.0)
                    erin += (x["soc_einde"] - x["soc_start"]) / 100 * w["capaciteit_kwh"]
            rendement = erin / geladen if geladen >= 30 else None
            gemeten = rendement is not None and 0.75 <= rendement <= 1
            if not gemeten:
                rendement = LAAD_RENDEMENT
            kwh100 = verbruik / rendement  # aan de laadpaal
            perioden = {}
            for d in (30, 365):
                lijst = [x for x in eigen if x["start"] >= nu - d * 86400]
                kwh = sum(x.get("kwh", 0.0) for x in lijst)
                if kwh < 1:
                    perioden[str(d)] = None
                    continue
                zon = min(sum(x.get("kwh_zon", 0.0) for x in lijst), kwh)
                net, kost = kwh - zon, sum(x.get("kost", 0.0) for x in lijst)
                gemist = sum(x.get("kwh_zon", 0.0) * inj_prijs(x["start"]) for x in lijst)
                perioden[str(d)] = {
                    "kwh": round(kwh, 1), "km": round(kwh / kwh100 * 100), "zon_pct": round(zon / kwh * 100),
                    "kost": round(kwh100 * kost / kwh, 2),
                    "net": round(kwh100 * kost / net, 2) if net >= 0.5 else None,
                    "gemist": round(kwh100 * gemist / zon, 2) if zon >= 0.5 else None}
            uit.append({"id": w["id"], "naam": w["naam"], "verbruik": round(verbruik, 1),
                        "verbruik_gemeten": bool(w.get("verbruik_gemeten")), "kwh100": round(kwh100, 1),
                        "verlies_pct": round((1 - rendement) * 100), "verlies_gemeten": gemeten, "perioden": perioden})
        return uit

    def laadrapport_html(self, maand, wagen):
        """Afdrukbaar maandrapport van de laadsessies van één wagen (bv. voor de terugbetaling door je werkgever)."""
        if not re.fullmatch(r"\d{4}-\d{2}", maand or ""):
            maand = lokale_tijd(time.time(), "%Y-%m")
        with self.lock:
            alle = self.db.sessies(time.time() - 400 * 86400)
        lijst = [x for x in alle if lokale_tijd(x["start"], "%Y-%m") == maand and (not wagen or x.get("wagen") == wagen)]
        s = self.settings
        gewest = s.get("laad_gewest", "vlaanderen")
        eigen = s.get("laad_tarief_eigen") or 0.0
        creg, zeker = creg_tarief(maand, gewest)
        tarief = eigen or creg or 0.0
        e = lambda x: html.escape(str(x))  # noqa: E731
        k = lambda x: f"{x:,.2f}".replace(",", " ").replace(".", ",")  # noqa: E731
        kwh = sum(x.get("kwh", 0.0) for x in lijst)
        zon = sum(x.get("kwh_zon", 0.0) for x in lijst)
        kost = sum(x.get("kost", 0.0) for x in lijst)
        maandnaam = datetime.strptime(maand + "-01", "%Y-%m-%d").strftime("%m/%Y")
        regels = "".join(
            f"<tr><td>{lokale_tijd(x['start'], '%d/%m/%Y')}</td><td>{lokale_tijd(x['start'], '%H:%M')}–{lokale_tijd(x['einde'], '%H:%M')}</td>"
            f"<td class=r>{k(x.get('kwh', 0))}</td><td class=r>{k(x.get('kwh_zon', 0))}</td><td class=r>€ {k(x.get('kost', 0))}</td>"
            f"<td class=r>€ {k(x.get('kwh', 0) * tarief)}</td></tr>" for x in sorted(lijst, key=lambda x: x["start"]))
        bron = (f"eigen tarief € {k(eigen)}/kWh" if eigen else
                f"CREG-tarief {gewest.capitalize()} € {str(round(creg, 4)).replace('.', ',')}/kWh"
                + ("" if zeker else " (laatst bekende kwartaal – controleer het tarief voor deze maand)")
                + (" (onder voorbehoud: nog niet officieel bevestigd)" if zeker and f"{maand[:4]}-{(int(maand[5:]) - 1) // 3 + 1}" in CREG_VOORBEHOUD else ""))
        return f"""<!doctype html><html lang=nl><head><meta charset=utf-8><title>Laadrapport {e(wagen or 'alle wagens')} {maandnaam}</title>
<style>body{{font:14px system-ui,sans-serif;color:#111;max-width:820px;margin:24px auto;padding:0 16px}}
h1{{font-size:22px;margin:0 0 4px}} table{{width:100%;border-collapse:collapse;margin:14px 0}} th,td{{padding:6px 8px;border-bottom:1px solid #ddd;text-align:left}}
th{{background:#f1f4f3}} .r{{text-align:right}} tfoot td{{font-weight:700;border-top:2px solid #333}} .sub{{color:#555;font-size:12.5px}}
.knop{{padding:8px 14px;font:inherit;margin:10px 0}} @media print{{.knop{{display:none}}}}</style></head><body>
<button class=knop onclick="window.print()">🖨️ Afdrukken of bewaren als PDF</button>
<h1>Laadrapport thuisladen – {maandnaam}</h1>
<div>Wagen: <b>{e(wagen or 'alle wagens')}</b> · {len(lijst)} laadsessies · opgemaakt {lokale_tijd(time.time(), '%d/%m/%Y')}</div>
<table><thead><tr><th>Datum</th><th>Tijd</th><th class=r>Geladen (kWh)</th><th class=r>Waarvan zon (kWh)</th><th class=r>Werkelijke kost net</th><th class=r>Vergoeding</th></tr></thead>
<tbody>{regels or '<tr><td colspan=6>Geen laadsessies in deze maand.</td></tr>'}</tbody>
<tfoot><tr><td colspan=2>Totaal</td><td class=r>{k(kwh)}</td><td class=r>{k(zon)}</td><td class=r>€ {k(kost)}</td><td class=r>€ {k(kwh * tarief)}</td></tr></tfoot></table>
<p><b>Te vergoeden: € {k(kwh * tarief)}</b> = {k(kwh)} kWh × {bron}.</p>
<p class=sub>Geladen kWh gemeten via de laadpaal door Kwartiermeester. "Werkelijke kost net" = wat de stroom van het net kostte aan je dynamische all-in prijs; zonnestroom telt daar als gratis.
Voor een officiële terugbetaling kan je werkgever ook de meterstand van de (MID-)meter in je laadpaal vragen. Het CREG-tarief is het maximaal vaste bedrag per kWh dat de FOD Financiën aanvaardt.</p>
</body></html>"""

    # ------------------------------------------------------- Smart: laaddoel en voorverwarmen
    def _wagen_sturen(self, nu):
        if nu - getattr(self, "_wagen_stuur_t", 0) < 60:
            return
        self._wagen_stuur_t = nu
        wagen = self.voertuig()
        if not wagen or self.lp_verbonden is False:
            return
        if wagen.get("laaddoel_entiteit"):
            doel = self.plan_info["doel_soc"] if self.plan_info and self.plan_info.get("doel_soc") else wagen["max_soc"]
            try:
                huidig = self.ha.getal(wagen["laaddoel_entiteit"])
            except Exception:  # noqa: BLE001
                huidig = None
            if (huidig is None or abs(huidig - doel) >= 1) and nu - self.laaddoel_gezet.get(wagen["id"], 0) >= 600:
                self.laaddoel_gezet[wagen["id"]] = nu
                self.ha.dienst("number", "set_value", {"entity_id": wagen["laaddoel_entiteit"], "value": int(doel)})
                self.gebeurtenis(f"{wagen['naam']}: laaddoel in de wagen op {int(doel)} % gezet")
        minuten = wagen.get("voorverwarmen_min") or 0
        ent = wagen.get("klimaat_entiteit")
        v = volgende_vertrek_wagen(nu, wagen)
        if minuten and ent and v and 0 < v[0] - nu <= minuten * 60 and self.voorverwarmd.get(wagen["id"]) != v[0]:
            self.voorverwarmd[wagen["id"]] = v[0]
            dom = ent.split(".", 1)[0]
            dienst = {"climate": ("climate", "turn_on"), "switch": ("switch", "turn_on"),
                      "button": ("button", "press")}.get(dom, ("homeassistant", "turn_on"))
            self.ha.dienst(dienst[0], dienst[1], {"entity_id": ent})
            self.gebeurtenis(f"{wagen['naam']}: voorverwarmen gestart (vertrek {lokale_tijd(v[0])})")
            self.melding("auto", f"🌡️ {wagen['naam']} warmt voor", f"Klaar voor vertrek om {lokale_tijd(v[0])}.", wacht_s=1800)

    def _toestellen_nu(self):
        """Verbruik nu van toestellen met een vermogenssensor. Toestellen die je zelf start (wasmachine, droogkast…)
        gaan voor: staat hetzelfde toestel ook bij de grootverbruikers (zelfde sensor of naam), dan telt het één keer."""
        uit, gezien = [], set()
        def sleutels(naam, sensor):
            return {("n", naam.strip().lower())} | ({("s", sensor)} if sensor else set())
        for t in self.settings.get("taken") or []:
            if t["id"] in self.toestel_w:
                k = sleutels(t["naam"], t.get("vermogen_sensor"))
                if k & gezien:
                    continue
                gezien |= k
                uit.append({"id": t["id"], "naam": t["naam"], "w": round(self.toestel_w[t["id"]]), "soort": "taak"})
        for m in self.settings.get("meetpunten") or []:
            if m["id"] in getattr(self, "meet_w", {}):
                k = sleutels(m["naam"], m.get("sensor"))
                if k & gezien:
                    continue
                gezien |= k
                uit.append({"id": m["id"], "naam": m["naam"], "w": round(self.meet_w[m["id"]]), "soort": "meten",
                            "geschat": m["id"] in getattr(self, "meet_geschat", set()),
                            "airco": (m.get("aan_entiteit") or "").startswith("climate.")})
        for v in self.settings.get("verbruikers") or []:
            toestand = self.vb_toestand.get(v["id"], {})
            if v.get("vermogen_sensor") and toestand.get("w") is not None:
                k = sleutels(v["naam"], v.get("vermogen_sensor"))
                if k & gezien:
                    continue
                gezien |= k
                uit.append({"id": v["id"], "naam": v["naam"], "w": round(max(toestand["w"], 0)), "soort": "verbruiker"})
        return uit

    # ------------------------------------------------------- airco's (climate)
    def _aircos(self):
        return [m for m in self.settings.get("meetpunten") or [] if (m.get("aan_entiteit") or "").startswith("climate.")]

    def _airco_lees(self, m):
        st = self.ha.toestand(m["aan_entiteit"])
        a = st.get("attributes") or {}
        def getal(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return None
        info = {"modus": str(st.get("state") or ""), "modi": list(a.get("hvac_modes") or []),
                "doel_temp": getal(a.get("temperature")), "binnen_temp": getal(a.get("current_temperature")),
                "min": getal(a.get("min_temp")) or 16.0, "max": getal(a.get("max_temp")) or 30.0,
                "stap": getal(a.get("target_temp_step")) or 0.5,
                "ventilator": a.get("fan_mode"), "ventilatoren": list(a.get("fan_modes") or []),
                "swing_v": a.get("swing_mode"), "swing_v_standen": list(a.get("swing_modes") or []),
                "swing_h": a.get("swing_horizontal_mode"), "swing_h_standen": list(a.get("swing_horizontal_modes") or []),
                "extra": self._airco_extra(m),
                "actie": a.get("hvac_action")}
        # Geeft de airco zelf al swingstanden, dan de dubbele keuzelijsten van hetzelfde toestel weglaten
        def dubbel(x):
            tekst = (x["entiteit"] + " " + x["naam"]).lower()
            return (info["swing_v_standen"] and re.search(r"vert|up|down|boven|onder", tekst)) or \
                (info["swing_h_standen"] and re.search(r"horiz|left|right|links|rechts", tekst))
        info["extra"] = [x for x in info["extra"] if not dubbel(x)]
        self.airco_info[m["id"]] = info
        return info

    def _airco_extra(self, m):
        """Sommige integraties (bv. Panasonic Comfort Cloud) zetten het swingen niet in de climate-entiteit maar in
        aparte select-entiteiten van hetzelfde toestel. Die zoeken we één keer per 10 min op."""
        cache = getattr(self, "_airco_extra_cache", {}).get(m["id"])
        nu = time.time()
        if not cache or nu - cache[0] > 600:
            ids = []
            try:
                tekst = self.ha.template("{{ device_entities(device_id('%s')) | select('match', 'select\\.') | list | join(',') }}"
                                         % m["aan_entiteit"])
                ids = [i for i in tekst.split(",") if re.search(r"(swing|vane|louver|lamel|richting|direction|airflow)", i)]
            except Exception as e:  # noqa: BLE001
                log.info("Extra airco-instellingen zoeken: %s", e)
            self._airco_extra_cache = {**getattr(self, "_airco_extra_cache", {}), m["id"]: (nu, ids)}
            cache = (nu, ids)
        vorige = getattr(self, "_airco_extra_st", {}).get(m["id"])
        if vorige and nu - vorige[0] < 20:  # standen hoogstens om de 20 s opnieuw lezen
            return vorige[1]
        uit = []
        for eid in cache[1][:4]:
            try:
                st = self.ha.toestand(eid)
            except Exception:  # noqa: BLE001
                continue
            a = st.get("attributes") or {}
            naam = str(a.get("friendly_name") or eid)
            uit.append({"entiteit": eid, "naam": naam, "waarde": st.get("state"), "opties": list(a.get("options") or [])})
        self._airco_extra_st = {**getattr(self, "_airco_extra_st", {}), m["id"]: (nu, uit)}
        return uit

    def _airco_zet(self, m, temp, veilig=False):
        self.ha.dienst("climate", "set_temperature", {"entity_id": m["aan_entiteit"], "temperature": temp}, veilig=veilig)

    def _airco_sturen(self, nu, ber):
        """Slim: bij een dreigende piek even zachter (verwarmen: lager, koelen: hoger), bij zon-overschot of een
        negatieve prijs wat extra (voorverwarmen/voorkoelen). Nooit aan- of uitzetten (dat doet enkel nacht.py), alleen de doeltemperatuur
        tijdelijk verschuiven t.o.v. jouw eigen instelling (basis). Verander je zelf de temperatuur, dan wordt dat
        de nieuwe basis."""
        s = self.settings
        for m in self._aircos():
            a = self.airco.setdefault(m["id"], {"basis": None, "geschreven": None, "reden": "", "sinds": 0.0})
            if self.nacht_bezig(m["id"]):  # wordt net uitgezet: geen nieuwe temperatuur sturen
                continue
            try:
                info = self._airco_lees(m)
            except Exception as e:  # noqa: BLE001
                log.info("Airco %s lezen: %s", m["naam"], e)
                continue
            temp, modus = info["doel_temp"], info["modus"]
            if temp is None or modus not in ("heat", "cool"):
                a.update(geschreven=None, reden="")
                continue
            # Zelf veranderd (niet de waarde die wij schreven)? Dan is dat de nieuwe basis.
            if nu - a["sinds"] >= 30 and (a["geschreven"] is None or abs(temp - a["geschreven"]) > 0.05):
                if a["geschreven"] is not None:
                    self.gebeurtenis(f"Airco {m['naam']}: zelf op {temp:g} °C gezet – dat is de nieuwe basis")
                a["basis"], a["geschreven"] = temp, None
            if a["basis"] is None:
                a["basis"] = temp
            basis, richting = a["basis"], (1 if modus == "heat" else -1)
            doel, reden = basis, ""
            if s["actief"] and m.get("slim"):
                piek = ber["prognose_w"] > self.doel_w(nu) - s["marge_w"]
                zon = self.neg_nu or (self.net_w is not None and self.net_w < -800)
                if piek and m.get("piek_graden"):
                    doel, reden = basis - richting * m["piek_graden"], "kwartierpiek dreigt"
                elif zon and m.get("zon_graden"):
                    doel = basis + richting * m["zon_graden"]
                    reden = "negatieve prijs" if self.neg_nu else "zon-overschot"
                elif m.get("zon_graden") and kwartier_start(nu) in self.airco_plan(nu).get(m["id"], {}):
                    doel = basis + richting * m["zon_graden"]
                    reden = ("voorverwarmen" if modus == "heat" else "voorkoelen") + " voor de dure uren"
            stap = info["stap"] or 0.5
            doel = min(max(round(doel / stap) * stap, info["min"]), info["max"])
            if abs(doel - temp) < 0.05:
                a["reden"] = reden
                continue
            if self.ha.droog:  # testmodus: alleen tonen wat hij zou doen, niets schrijven
                a["reden"] = f"zou {doel:g} °C zetten" + (f" ({reden})" if reden else "")
                continue
            naar_piek = reden == "kwartierpiek dreigt"
            if not naar_piek and nu - a["sinds"] < 300:  # niet pendelen: hoogstens om de 5 min (piek mag meteen)
                continue
            try:
                self._airco_zet(m, doel)
            except Exception as e:  # noqa: BLE001
                log.warning("Airco %s sturen mislukt: %s", m["naam"], e)
                continue
            a.update(geschreven=None if abs(doel - basis) < 0.05 else doel, reden=reden, sinds=nu)
            self.gebeurtenis(f"Airco {m['naam']}: {doel:g} °C" + (f" ({reden})" if reden else " (terug naar je eigen instelling)"))

    def _airco_herstellen(self, reden):
        """Elke airco die wij verschoven hebben terug naar de eigen instelling (ook in testmodus)."""
        for m in self._aircos():
            a = self.airco.get(m["id"])
            if not a or a.get("geschreven") is None or a.get("basis") is None:
                continue
            try:
                self._airco_zet(m, a["basis"], veilig=True)
                a.update(geschreven=None, reden="", sinds=time.time())
                self.gebeurtenis(f"Airco {m['naam']}: terug naar {a['basis']:g} °C ({reden})")
            except Exception as e:  # noqa: BLE001
                log.warning("Airco %s herstellen mislukt: %s", m["naam"], e)

    def aircos_status(self):
        uit = []
        for m in self._aircos():
            i = self.airco_info.get(m["id"]) or {}
            a = self.airco.get(m["id"]) or {}
            uit.append({"id": m["id"], "naam": m["naam"], "entiteit": m["aan_entiteit"], "slim": m.get("slim", False),
                        "piek_graden": m.get("piek_graden"), "zon_graden": m.get("zon_graden"),
                        "basis": a.get("basis"), "reden": a.get("reden") or "",
                        "w": None if m["id"] not in self.meet_w else round(self.meet_w[m["id"]]),
                        "geschat": m["id"] in getattr(self, "meet_geschat", set()), **i})
        return uit

    def airco_bedienen(self, data):
        """Bediening vanuit het dashboard. De entiteit komt altijd uit de instellingen, nooit uit het verzoek."""
        m = next((x for x in self._aircos() if x["id"] == str(data.get("id"))), None)
        if not m:
            raise ValueError("onbekende airco")
        actie, waarde = data.get("actie"), data.get("waarde")
        with self.lock:
            info = self.airco_info.get(m["id"]) or self._airco_lees(m)
            a = self.airco.setdefault(m["id"], {"basis": None, "geschreven": None, "reden": "", "sinds": 0.0})
            if actie == "modus":
                if waarde not in (info.get("modi") or []):
                    raise ValueError("onbekende modus")
                self.ha.dienst("climate", "set_hvac_mode", {"entity_id": m["aan_entiteit"], "hvac_mode": waarde}, veilig=True)
            elif actie == "temp":
                t = float(waarde)
                if not math.isfinite(t) or not info["min"] <= t <= info["max"]:
                    raise ValueError(f"temperatuur tussen {info['min']:g} en {info['max']:g} °C")
                self._airco_zet(m, t, veilig=True)
                a.update(basis=t, geschreven=None, reden="", sinds=time.time())  # jouw keuze = nieuwe basis
            elif actie == "ventilator":
                if waarde not in (info.get("ventilatoren") or []):
                    raise ValueError("onbekende ventilatorstand")
                self.ha.dienst("climate", "set_fan_mode", {"entity_id": m["aan_entiteit"], "fan_mode": waarde}, veilig=True)
            elif actie in ("swing_v", "swing_h"):
                standen = info.get("swing_v_standen" if actie == "swing_v" else "swing_h_standen") or []
                if waarde not in standen:
                    raise ValueError("onbekende swingstand")
                if actie == "swing_v":
                    self.ha.dienst("climate", "set_swing_mode", {"entity_id": m["aan_entiteit"], "swing_mode": waarde}, veilig=True)
                else:
                    self.ha.dienst("climate", "set_swing_horizontal_mode",
                                   {"entity_id": m["aan_entiteit"], "swing_horizontal_mode": waarde}, veilig=True)
            elif actie == "extra":
                # select-entiteit van hetzelfde toestel; entiteit én optie moeten uit wat we zelf vonden komen
                doel = next((x for x in info.get("extra") or [] if x["entiteit"] == (data.get("entiteit") or "")), None)
                if not doel or waarde not in doel["opties"]:
                    raise ValueError("onbekende instelling")
                self.ha.dienst("select", "select_option", {"entity_id": doel["entiteit"], "option": waarde}, veilig=True)
            elif actie == "slim":
                m["slim"] = bool(waarde)
                self.settings_bestand.bewaren(self.settings)
                if not m["slim"] and a.get("geschreven") is not None:
                    self._airco_zet(m, a["basis"], veilig=True)
                    a.update(geschreven=None, reden="", sinds=time.time())
            else:
                raise ValueError("onbekende actie")
            self.gebeurtenis(f"Airco {m['naam']}: {actie} → {waarde} (dashboard)")
            getattr(self, "_airco_extra_st", {}).pop(m["id"], None)  # meteen de nieuwe stand tonen
            try:
                self._airco_lees(m)
            except Exception:  # noqa: BLE001
                pass
            return {"ok": True, "aircos": self.aircos_status()}

    def _schatting_w(self, m):
        """Geschat vermogen van een toestel zonder meter. Een airco (climate) die aan staat maar niets doet
        (hvac_action idle) telt voor 15 %; uit = 0 W. None als de toestand niet te lezen is."""
        try:
            st = self.ha.toestand(m["aan_entiteit"])
        except Exception:  # noqa: BLE001
            return None
        toestand = str(st.get("state") or "").lower()
        if toestand in ("unavailable", "unknown", ""):
            return None
        if toestand in ("off", "uit", "false", "idle", "standby"):
            return 0.0
        actie = str((st.get("attributes") or {}).get("hvac_action") or "").lower()
        if actie in ("off",):
            return 0.0
        if actie in ("idle",):
            return m["schatting_w"] * 0.15
        return float(m["schatting_w"])

    def _getal_of_none(self, entiteit):
        if not entiteit:
            return None
        try:
            st = self.ha.toestand(entiteit)
            waarde = float(st["state"])
            if (st.get("attributes") or {}).get("unit_of_measurement") == "kW":
                waarde *= 1000
            return waarde
        except Exception:  # noqa: BLE001
            return None

    def _kwh_of_none(self, entiteit):
        if not entiteit:
            return None
        try:
            st = self.ha.toestand(entiteit)
            waarde = float(st["state"])
            if (st.get("attributes") or {}).get("unit_of_measurement") == "Wh":
                waarde /= 1000
            return waarde
        except Exception:  # noqa: BLE001
            return None

    def _fasen_lezen(self):
        s = self.settings
        try:
            st = str(self.ha.toestand(s["lp_entiteit_fasen"])["state"]).strip().lower()
        except Exception:  # noqa: BLE001
            return
        dom = s["lp_entiteit_fasen"].split(".", 1)[0]
        if dom == "switch":
            drie = (st == "on") != bool(s["lp_fasen_omgekeerd"])
            self.fasen_actief = 3 if drie else 1
        elif dom == "select":
            self.fasen_actief = 1 if st == str(s["lp_fasen_optie_1"]).lower() else 3
        else:
            try:
                self.fasen_actief = 1 if float(st) < 2 else 3
            except ValueError:
                return
        self.fasen_gelezen = True

    def _fasen_zetten(self, fasen):
        s = self.settings
        ent = s["lp_entiteit_fasen"]
        dom = ent.split(".", 1)[0]
        if dom == "switch":
            aan = (fasen == 3) != bool(s["lp_fasen_omgekeerd"])
            self.ha.dienst("switch", "turn_on" if aan else "turn_off", {"entity_id": ent})
        elif dom == "select":
            optie = s["lp_fasen_optie_1"] if fasen == 1 else s["lp_fasen_optie_3"]
            self.ha.dienst("select", "select_option", {"entity_id": ent, "option": optie})
        else:
            self.ha.dienst("number", "set_value", {"entity_id": ent, "value": fasen})

    def _lp_vermogen_schatting(self):
        if self.lp_verbonden is False:
            return 0.0  # geen auto aan de laadpaal: hij kan niets verbruiken
        if self.lp_w is not None:
            w = self.lp_w
        elif self.settings.get("lp_entiteit_vermogen"):
            return 0.0  # er is een vermogenssensor, maar die is nu niet leesbaar: niets verzinnen
        elif self.lp_aan and self.lp_ingesteld_a:
            w = self.lp_ingesteld_a * self.lp_w_per_a()
        else:
            return 0.0
        # De auto kan nooit meer trekken dan wat er in huis binnenkomt (zon + net − batterij). Geeft de sensor
        # (of de schatting) meer, dan klopt die niet: begrenzen en één keer per uur melden.
        if self.net_w is not None and self.pv_w is not None:
            totaal = max(self.pv_w + self.net_w - (self.batt_w or 0.0), 0.0)
            if w > totaal + 500:
                nu = time.time()
                if nu - getattr(self, "_lp_onmogelijk_t", 0) > 3600:
                    self._lp_onmogelijk_t = nu
                    bron = self.settings.get("lp_entiteit_vermogen") or "geschat uit laadstroom × spanning"
                    self.gebeurtenis(f"Laadpaal meldt {w_tekst(w)}, maar het huis verbruikt in totaal maar {w_tekst(totaal)}. "
                                     f"Het laadvermogen ({bron}) klopt niet – kies bij Laadpaal → Koppeling de sensor "
                                     "met het echte laadvermogen.")
                w = totaal
        return w

    # ------------------------------------------------------- kwartier
    def _integreren(self, nu):
        afname = max(self.net_w or 0.0, 0.0) if self.verbonden() else 0.0
        lp = self._lp_vermogen_schatting()
        foto = self._piek_foto_nemen(lp)
        if self.vorige_t is None or nu - self.vorige_t > 60:
            q = kwartier_start(nu)
            if q != self.q_start:
                self.q_start, self.q_wh = q, 0.0
            sinds = self.vorige_t if (self.vorige_t and self.vorige_t > q) else None
            if sinds is None and self.q_wh == 0.0:
                sinds = q
            if sinds is not None:
                self.q_wh += afname * (nu - sinds) / 3600
                self._piek_tellen(foto, nu - sinds)
        else:
            dt = nu - self.vorige_t
            if self.settings["lp_plan_actief"]:
                self.plan_geladen_wh += lp * dt / 3600
            t0 = self.vorige_t
            while True:
                q_einde = self.q_start + KWARTIER
                if nu < q_einde:
                    self.q_wh += self.vorige_afname * (nu - t0) / 3600
                    self._piek_tellen(self._pk_foto, nu - t0)
                    break
                self.q_wh += self.vorige_afname * (q_einde - t0) / 3600
                self._piek_tellen(self._pk_foto, q_einde - t0)
                self._kwartier_afsluiten()
                t0 = q_einde
                self.q_start, self.q_wh = q_einde, 0.0
        self.vorige_t = nu
        self.vorige_afname = afname
        self._pk_foto = foto

    def _kwartier_afsluiten(self):
        gem = self.q_wh * 4
        maand = lokale_tijd(self.q_start, "%Y-%m")
        vorig = next((p["piek_w"] for p in self.db.maandpieken(2) if p["maand"] == maand), 0)
        self.db.kwartier_opslaan(self.q_start, gem)
        pieken = {p["maand"]: p for p in self.db.maandpieken(2)}
        if maand in pieken and pieken[maand]["ts"] == self.q_start and gem > FLUVIUS_MINIMUM_W:
            self.gebeurtenis(f"Nieuwe maandpiek: {w_tekst(gem)} om {lokale_tijd(self.q_start)}")
            u = self._piek_bewaren(gem, vorig)
            toen = piek.toen_draaide(u) if u else ""
            if toen and gem > self.settings["doel_w"]:
                self.gebeurtenis(f"Piekuitleg {lokale_tijd(self.q_start)}: {toen}. {u['advies']}")
            if self.settings.get("melding_nieuwe_piek") and gem > self.settings["doel_w"]:
                self._melden("📈 Nieuwe maandpiek",
                             f"Het kwartier van {lokale_tijd(self.q_start)} kwam uit op {w_tekst(gem)}, "
                             f"boven je doel van {w_tekst(self.settings['doel_w'])}."
                             + (f"\nToen draaide: {toen}." + (f" {u['batterij']}" if u["batterij"] else "") + f"\n💡 {u['advies']}"
                                if toen else ""))
        self._maandpiek_cache = (0.0, None, 0)
        if gem > self.settings["doel_w"]:
            self.gebeurtenis(f"Kwartier {lokale_tijd(self.q_start)} boven doel: {w_tekst(gem)}")

    # ------------------------------------------------------- budget
    def berekenen(self, nu=None):
        nu = nu or time.time()
        s = self.settings
        doel = self.doel_w(nu) - s["marge_w"]
        verstreken = max(nu - self.q_start, 0)
        resterend_echt = max(KWARTIER - verstreken, 0)
        resterend = max(resterend_echt, 60)
        afname = max(self.net_w or 0.0, 0.0)
        budget = (doel / 4 - self.q_wh) * 3600 / resterend
        budget = min(max(budget, 0), doel + s["max_boost_w"])
        prognose = (self.q_wh + afname * resterend_echt / 3600) * 4
        return {
            "doel_effectief_w": doel,
            "verstreken_s": int(verstreken),
            "kwartier_wh": round(self.q_wh, 1),
            "kwartier_gem_tot_nu_w": round(self.q_wh * 3600 / verstreken) if verstreken > 5 else None,
            "budget_w": int(round(budget)),
            "prognose_w": int(round(prognose)),
        }

    def cap_kost(self, gemiddelde_w, jaar=None):
        """Kost van het capaciteitstarief per maand (€) bij dit 12-maandengemiddelde."""
        tarief = self.cap_tarief_voor(jaar) if jaar else self.settings.get("cap_tarief") or 0.0
        if not tarief or gemiddelde_w is None:
            return None
        return max(gemiddelde_w, FLUVIUS_MINIMUM_W) / 1000 * tarief / 12

    def maandpiek_w(self, nu=None):
        """Hoogste afgesloten kwartier van deze maand (W), 1× per minuut uit de database."""
        nu = nu or time.time()
        t, maand, w = self._maandpiek_cache
        m = lokale_tijd(nu, "%Y-%m")
        if nu - t > 60 or maand != m:
            piek = next((p for p in self.db.maandpieken(2) if p["maand"] == m), None)
            w = piek["piek_w"] if piek else 0
            self._maandpiek_cache = (nu, m, w)
        return w

    def doel_w(self, nu=None):
        """Het doel waarmee nu gestuurd wordt. Met 'slim maanddoel' mag het tot net onder de piek
        die deze maand al staat: die piek betaal je toch, dus alles daaronder kost niets extra."""
        s = self.settings
        doel = s["doel_w"]
        if s.get("maanddoel_slim"):
            piek = self.maandpiek_w(nu)
            doel = max(doel, min(piek - 100, s["maanddoel_max_w"]))
        return int(doel)

    def _ruimte(self, budget):
        """Vermogen dat er nog bij mag t.o.v. de huidige netafname."""
        return budget - (self.net_w or 0.0)

    # ------------------------------------------------------- plan
    def plan_berekenen(self, nu):
        s = self.settings
        wagen = self.voertuig()
        self.auto_plan_w = {}
        if s["lp_plan_actief"]:
            bron, vertrek = "handmatig", volgende_vertrek(nu, s["lp_plan_vertrek"])
            op_soc = self.auto_soc is not None
            doel_soc = s["lp_plan_soc"]
        else:
            v = volgende_vertrek_wagen(nu, wagen) if wagen else None
            if not (v and self.auto_soc is not None and self.lp_verbonden is not False and s["lp_modus"] != "uit"
                    and v[0] - nu <= 24 * 3600 and self.auto_plan_klaar != v[0]):
                self.plan_kwartieren = []
                self.plan_info = None
                return None
            bron, (vertrek, doel_soc), op_soc = "schema", v, True
        if op_soc:
            rest_wh = max((doel_soc - self.auto_soc) / 100 * wagen["capaciteit_kwh"] * 1000 / 0.9, 0) if wagen else 0
        else:
            rest_wh = max(s["lp_plan_kwh"] * 1000 - self.plan_geladen_wh, 0)
        self.plan_zon_kwh = 0.0
        if s["lp_modus"] in ("zon", "slim") and s.get("zon_aandeel_auto", 0) > 0:
            try:
                self.plan_zon_kwh = self.zon_kwh_tussen(nu, vertrek) * s["zon_aandeel_auto"] / 100
            except Exception:  # noqa: BLE001
                self.plan_zon_kwh = 0.0
        nodig_net_wh = max(rest_wh - self.plan_zon_kwh * 1000, 0)
        if rest_wh <= 50:
            naam = wagen["naam"] if wagen else "auto"
            tekst = (f"Laadplan klaar: {naam} op {self.auto_soc:.0f} %" if op_soc else
                     f"Laadplan klaar: {self.plan_geladen_wh / 1000:.1f} kWh geladen")
            if bron == "handmatig":
                s["lp_plan_actief"] = False
                self.settings_bestand.bewaren(s)
            else:
                self.auto_plan_klaar = vertrek
            self.gebeurtenis(tekst)
            self.melding("auto", "✅ Laadplan klaar", tekst, dringend=True)
            self.plan_kwartieren = []
            self.plan_info = None
            return None
        plan_w = max(min(self.lp_max_w(), self.doel_w(nu) - s["marge_w"] - 1000), self.lp_min_w())
        nodig = math.ceil(nodig_net_wh / (plan_w * KWARTIER / 3600))
        kandidaten = []
        q = kwartier_start(nu)
        groen = s.get("lp_groen") and getattr(self, "groen", None)
        while q < vertrek:
            p = self.allin(self.prijzen.epex_op(q))
            p = p if p is not None else 99.0
            if groen:
                # Groen laden: een kwartier met veel zon/wind op het net 'telt' goedkoper (max. lp_groen_weging €/kWh)
                g = self.groen_op(q)
                if g:
                    p -= s.get("lp_groen_weging", 0.05) * g[0] / 100
            kandidaten.append((p, q))
            q += KWARTIER
        if self.samen_aan():  # samen met de batterij en je huisverbruik (planner.py)
            self.plan_kwartieren, haalbaar = self.samen_auto(nu, kandidaten, nodig_net_wh)
            nodig = len(self.plan_kwartieren)
            gekozen = [(p, q) for p, q in kandidaten if q in self.auto_plan_w]
            if self.auto_plan_w:
                plan_w = sum(self.auto_plan_w.values()) / nodig
        else:
            haalbaar = nodig <= len(kandidaten)
            gekozen = sorted(kandidaten)[:nodig]
            self.plan_kwartieren = sorted(q for _, q in gekozen)
        self.plan_info = {
            "bron": bron, "wagen": wagen["naam"] if wagen else None,
            "vertrek": vertrek, "rest_kwh": round(rest_wh / 1000, 1),
            "geladen_kwh": round(self.plan_geladen_wh / 1000, 1),
            "kwartieren": len(self.plan_kwartieren), "nodig": nodig, "op_soc": op_soc,
            "doel_soc": doel_soc if op_soc else None,
            "haalbaar": haalbaar, "plan_w": int(plan_w),
            "gem_prijs": round(sum(p for p, _ in gekozen) / len(gekozen), 3) if gekozen else None,
            "zon_kwh": round(self.plan_zon_kwh, 1),
        }
        return self.plan_info

    # ------------------------------------------------------- laadpaal
    def _laadpaal_beslissen(self, nu, ber):
        s = self.settings
        modus = s["lp_modus"]
        lp_nu = self._lp_vermogen_schatting()
        budget = ber["budget_w"]
        net_ruimte = lp_nu + self._ruimte(budget)  # max. laadvermogen binnen het piekbudget
        verbonden = self.lp_verbonden is not False

        self.lp_netladen = False
        self.lp_zon_grace = False
        if not s["actief"] or not self.verbonden():
            return 0, "beheer uit of geen meting"
        if not verbonden:
            self.zon_boven_sinds = self.zon_onder_sinds = None
            return 0, "geen auto verbonden"
        if modus == "uit":
            return 0, "modus Uit"
        wagen = self.voertuig()
        if wagen and self.auto_soc is not None and self.auto_soc >= wagen["max_soc"]:
            if self.lp_aan:
                self.melding("auto", "✅ Auto vol", f"{wagen['naam']} staat op {self.auto_soc:.0f} %.", wacht_s=3600)
            return 0, f"{wagen['naam']} vol ({self.auto_soc:.0f} % ≥ {wagen['max_soc']:.0f} %)"

        prijs = self.prijs_nu(nu)
        net_reden = deel_w = None
        if wagen and self.auto_soc is not None and self.auto_soc < wagen["min_soc"]:
            net_reden = f"{wagen['naam']} onder minimum ({self.auto_soc:.0f} % < {wagen['min_soc']:.0f} %)"
        elif modus == "snel":
            net_reden = "Snel"
        elif kwartier_start(nu) in self.plan_kwartieren:
            deel_w = self.samen_auto_grens(nu)
            net_reden = ("vertrek " + DAGEN[datetime.fromtimestamp(self.plan_info["vertrek"]).weekday()] + " "
                         + lokale_tijd(self.plan_info["vertrek"]) if self.plan_info
                         and self.plan_info["bron"] == "schema" else "laadplan") + " (goedkoop kwartier)"
        elif self.neg_nu and s.get("neg_auto"):
            net_reden = "negatieve stroomprijs"
        elif modus == "slim":
            if prijs is not None and prijs <= s["lp_prijsgrens"]:
                net_reden = f"prijs {prijs:.3f} ≤ grens {s['lp_prijsgrens']:.3f}"

        if net_reden:
            self.lp_netladen = True
            self.zon_boven_sinds = self.zon_onder_sinds = None
            # Met ontlaadblokkering valt de batterij weg: wat ze nu levert, komt dan van het net.
            net_nu = self.net_w or 0.0
            if s["bat_ontlaadblokkering"] and self.ent.get("entiteit_batterij_max_ontladen"):
                net_nu += max(-(self.batt_w or 0.0), 0.0)
            # De auto heeft voorrang op het netladen van de batterij: dat vermogen geeft ze vrij.
            if self.netladen_actief:
                net_nu -= max(self.batt_w or 0.0, 0.0)
            ruimte = lp_nu + budget - net_nu
            doel = min(ruimte, self.lp_max_w())
            minw = self.lp_min_w()
            if deel_w is not None:  # dit kwartier delen auto en batterij: elk hun deel van de gezamenlijke planning
                doel = min(doel, deel_w)
            if doel >= minw:
                return doel, net_reden
            # Minimumstroom past niet in het (marge-)budget: toch laden als het kwartier
            # daarmee onder het echte doel blijft. Voorkomt telkens starten en stoppen.
            rest_s = max(KWARTIER - ber["verstreken_s"], 0)
            prognose = (self.q_wh + max(net_nu - lp_nu + minw, 0) * rest_s / 3600) * 4
            al_bezig = bool(self.lp_aan) and lp_nu > 100
            momentaan = max(net_nu - lp_nu + minw, 0)
            if prognose <= self.doel_w(nu) - 100 and momentaan <= self.doel_w(nu) + s["max_boost_w"] \
                    and (al_bezig or rest_s >= 300):
                return minw, f"{net_reden} – minimumstroom"
            return 0, f"{net_reden} – wacht: piekbudget vol"

        # Zonne-overschot: batterij heeft voorrang (haar laden telt niet als overschot,
        # haar ontladen wel als tekort) tot het ingestelde laadniveau.
        batt = self.batt_w or 0.0
        if self.soc is not None and self.soc >= s["lp_zon_batterij_soc"]:
            overschot = lp_nu - (self.net_w or 0.0) + batt
        else:
            overschot = lp_nu - (self.net_w or 0.0) + min(batt, 0.0)
        overschot = min(overschot, net_ruimte)
        minw = self.lp_min_w()
        laadt = bool(self.lp_aan) and lp_nu > 100
        if overschot >= minw:
            self.zon_onder_sinds = None
            self.zon_boven_sinds = self.zon_boven_sinds or nu
            if laadt or nu - self.zon_boven_sinds >= 60:
                return min(overschot, self.lp_max_w()), "zonne-overschot"
            return 0, "zonne-overschot – start binnen 1 min"
        self.zon_boven_sinds = None
        if laadt and overschot >= minw * 0.5:  # korte wolk: even doorladen, maar nooit vooral uit de batterij
            self.zon_onder_sinds = self.zon_onder_sinds or nu
            if nu - self.zon_onder_sinds < 180:
                self.lp_zon_grace = True
                return minw, "weinig zon – minimumstroom (stopt na 3 min)"
        return 0, "te weinig zonne-overschot"

    def _laadpaal_sturen(self, nu, doel_w, reden):
        s = self.settings
        self.lp_doel_w = int(doel_w)
        if not self.lp_gekoppeld():
            self.lp_reden = "laadpaal nog niet gekoppeld"
            return
        self.lp_reden = reden
        if self.fase_wissel_mogelijk():
            if nu < self.fase_wissel_tot:
                self.lp_reden = f"wisselt naar {self.fasen_actief} fase{'n' if self.fasen_actief == 3 else ''} – even wachten"
                doel_w = 0
            else:
                gewenst = self._fasen_bepalen(nu, doel_w)
                if gewenst != self.fasen_actief and nu - self.fase_laatste_wissel >= 300:
                    self._laadpaal_uit(nu, "fasen wisselen")
                    self._fasen_zetten(gewenst)
                    self.gebeurtenis(f"Laadpaal wisselt naar {gewenst} fase{'n' if gewenst == 3 else ''}")
                    self.fasen_actief = gewenst
                    self.fase_wissel_tot = nu + 45
                    self.fase_laatste_wissel = nu
                    self.lp_reden = f"wisselt naar {gewenst} fase{'n' if gewenst == 3 else ''}"
                    return
        stroom = int(doel_w // self.lp_w_per_a()) if doel_w > 0 else 0
        aan = stroom >= s["lp_min_a"]
        if doel_w > 0 and not aan and doel_w >= self.lp_min_w():
            stroom, aan = s["lp_min_a"], True  # tijdelijk op minimum tot de fasewissel
        stroom = min(max(stroom, s["lp_min_a"]), s["lp_max_a"]) if aan else 0
        snel_omlaag = self.lp_ingesteld_a is not None and stroom < self.lp_ingesteld_a
        if not snel_omlaag and nu - self.lp_laatst_geschreven < 15 and self.lp_aan == aan:
            return
        schakelaar = s.get("lp_entiteit_schakelaar")
        if aan:
            herhaal = s.get("lp_herhaal_s") or 0
            if herhaal and nu - self.lp_laatst_geschreven >= herhaal:
                self.lp_ingesteld_a = None  # opnieuw sturen zodat de laadpaal niet terugvalt
            if stroom != self.lp_ingesteld_a:
                self.ha.dienst("number", "set_value",
                               {"entity_id": s["lp_entiteit_stroom"], "value": stroom})
                self.lp_ingesteld_a = stroom
                self.lp_laatst_geschreven = nu
            if schakelaar and self.lp_aan is not True:
                self.ha.dienst("switch", "turn_on", {"entity_id": schakelaar})
                self.lp_laatst_geschreven = nu
            if self.lp_aan is not True:
                self.gebeurtenis(f"Laadpaal start: {stroom} A – {reden}")
                wagen = self.voertuig()
                self.melding("laadpaal", "🚗 Laden gestart",
                             f"{wagen['naam'] if wagen else 'De auto'} laadt met {stroom} A ({reden}).", wacht_s=900)
            self.lp_aan = True
        else:
            if self.lp_aan is not False:
                self._laadpaal_uit(nu, reden)
            self.lp_aan = False

    def _laadpaal_uit(self, nu, reden):
        s = self.settings
        schakelaar = s.get("lp_entiteit_schakelaar")
        if schakelaar:
            self.ha.dienst("switch", "turn_off", {"entity_id": schakelaar})
        else:
            self.ha.dienst("number", "set_value", {"entity_id": s["lp_entiteit_stroom"], "value": 0})
            self.lp_ingesteld_a = 0
        self.lp_laatst_geschreven = nu
        if self.lp_aan is True:
            self.gebeurtenis(f"Laadpaal stopt – {reden}")
            self.melding("laadpaal", "⏸️ Laden gestopt", f"Reden: {reden}.", wacht_s=900)
        self.lp_aan = False

    def _fasen_bepalen(self, nu, doel_w):
        drempel3 = self.settings["lp_min_a"] * self.lp_w_per_a(3)
        if doel_w <= 0:
            self.fase_laag_sinds = self.fase_hoog_sinds = None
            return self.fasen_actief
        if not self.lp_aan:  # nog niet aan het laden: meteen de juiste fasen kiezen
            return 1 if doel_w < drempel3 else 3
        if getattr(self, "lp_zon_grace", False):  # stopt zo dadelijk: niet wisselen
            return self.fasen_actief
        if self.fasen_actief == 3:
            self.fase_hoog_sinds = None
            if doel_w < drempel3:
                self.fase_laag_sinds = self.fase_laag_sinds or nu
                if nu - self.fase_laag_sinds >= 60:
                    return 1
            else:
                self.fase_laag_sinds = None
        else:
            self.fase_laag_sinds = None
            if doel_w >= drempel3 + 300:
                self.fase_hoog_sinds = self.fase_hoog_sinds or nu
                if nu - self.fase_hoog_sinds >= 180:
                    return 3
            else:
                self.fase_hoog_sinds = None
        return self.fasen_actief

    # ------------------------------------------------------- batterij
    def _batterij_toegestaan_laden(self, ber):
        s = self.settings
        if self.net_w is None:
            return None
        batt = max(self.batt_w or 0.0, 0.0)
        ruimte = ber["budget_w"] - s["batterij_reserve_w"] - self.net_w
        # Wil de auto van het net laden, dan houdt de batterij ruimte vrij voor de auto.
        if self.lp_netladen:
            lp_nu = self._lp_vermogen_schatting()
            claim = max(self.lp_doel_w, self.lp_min_w())
            ruimte -= max(claim - lp_nu, 0)
        toegestaan = min(max(batt + ruimte, 0), s["batterij_max_w"])
        return int(round(toegestaan / 100) * 100)

    def _buiten_info(self, nu):
        """Buitentemperatuur nu en verwacht voor morgen (voor het overzicht)."""
        t = getattr(self, "buiten_temp", None)
        if t is None:
            return None
        morgen = None
        try:
            morgen = self._temp_verwacht(nu + 86400, nu) if getattr(self, "temp_voorspelling", None) else None
        except Exception:  # noqa: BLE001
            pass
        return {"nu": round(t, 1), "morgen": morgen, "fout": getattr(self, "temp_voorspelling_fout", None)
                if str(self.settings.get("entiteit_buitentemp") or "").startswith("weather.") else None}

    def _kalibratie_bijwerken(self, nu):
        """Huawei kalibreert af en toe de batterij (batterijcontrole / SOH-kalibratie): een volledige laad- en
        ontlaadbeurt die de omvormer zelf stuurt. Herkennen, zodat Kwartiermeester niet tegenwerkt en het uitlegt."""
        if nu - self._soh_lees_t < 60:
            return
        self._soh_lees_t = nu
        if not self.soh_entiteit and nu - self._soh_zoek_t > 3600:
            self._soh_zoek_t = nu
            try:
                kand = sorted((t["entity_id"] for t in self.ha.alle_toestanden()
                               if re.fullmatch(r"sensor\.\w*soh_calibration_status(_\d+)?", t.get("entity_id", ""))
                               and "pack_" not in t["entity_id"]), key=len)
                self.soh_entiteit = kand[0] if kand else None
            except Exception:  # noqa: BLE001
                pass
        if not self.soh_entiteit:
            return
        try:
            st = str(self.ha.toestand(self.soh_entiteit)["state"]).strip().lower().replace("_", " ")
        except Exception:  # noqa: BLE001
            return
        nieuw = ("bezig" if st in ("in progress", "2", "bezig", "calibrating", "kalibreren") else
                 "vereist" if st in ("required", "1", "pending", "vereist", "nodig") else None)
        oud = self.bat_kalibratie
        if nieuw == oud:
            return
        self.bat_kalibratie = nieuw
        self._bat_cache = None
        if nieuw == "bezig":
            self.gebeurtenis("Huawei batterijcontrole gestart: de omvormer laadt en ontlaadt de batterij volledig. "
                             "Kwartiermeester stuurt de batterij tot het klaar is niet.")
            self.melding("batterij", "🔋 Huawei controleert de batterij",
                         "De omvormer laadt de batterij volledig op en ontlaadt ze daarna (kalibratie). Tijdens de controle "
                         "kan ze anders werken dan je gewoon bent. Kwartiermeester laat de batterij zolang met rust.", wacht_s=0)
        elif nieuw == "vereist":
            self.gebeurtenis("Huawei wil de batterij controleren (in afwachting) – dat start vanzelf.")
        elif oud == "bezig":
            self.gebeurtenis("Huawei batterijcontrole klaar: Kwartiermeester stuurt de batterij weer.")
            self.melding("batterij", "🔋 Batterijcontrole klaar", "Kwartiermeester stuurt de batterij weer zoals ingesteld.",
                         wacht_s=0)

    def _batterij_sturen(self, nu, ber):
        s = self.settings
        nummer = self.ent.get("entiteit_batterij_max_laden")
        sturen = s["actief"] and s["batterij_sturen"]
        try:
            self._kalibratie_bijwerken(nu)
        except Exception as e:  # noqa: BLE001
            log.info("Batterijcontrole nakijken mislukt: %s", e)
        if sturen and self.bat_kalibratie == "bezig":
            # Huawei kalibreert: niets tegenhouden of opdragen, alles vrijgeven tot het klaar is.
            if not self.batt_vrijgegeven and nu - getattr(self, "_vrijgeven_poging", 0.0) >= 60:
                self._vrijgeven_poging = nu
                self.batterij_vrijgeven("Huawei batterijcontrole")
            return
        if not sturen:
            if not self.batt_vrijgegeven and nu - getattr(self, "_vrijgeven_poging", 0.0) >= 60:
                self._vrijgeven_poging = nu  # lukt het niet, dan een minuut later opnieuw
                self.batterij_vrijgeven("sturing uitgeschakeld")
            return
        self.batt_vrijgegeven = False
        if not self.verbonden():
            return

        # Bij de start: een opdracht die nog van een vorige run (of versie) op de omvormer staat, eerst stoppen.
        # Wil Kwartiermeester nu laden of verkopen, dan start hij hieronder meteen een nieuwe opdracht met een duur.
        if not self.gedwongen_opgeruimd and self.batterij_device and not (self.netladen_actief or self.verkopen_actief):
            self.gedwongen_opgeruimd = True  # er liep niets: geen onnodige stop sturen (die zet sommige batterijen in standby)
        if not self.gedwongen_opgeruimd and self.batterij_device:
            if self._gedwongen_stoppen():
                self.gedwongen_opgeruimd = True
                self.netladen_actief = self.verkopen_actief = False
                self.netladen_laatst = self.verkopen_laatst = 0.0
                self.gebeurtenis("Opstart: eventuele oude laad- of ontlaadopdracht op de batterij gestopt")

        # 0. Verkopen: batterij bewust naar het net bij een hoge injectieprijs
        self._verkopen_sturen(nu)

        # 1. Ontladen tegenhouden: auto laadt van het net, sparen voor dure uren, negatieve prijs
        redenen = []
        if s["bat_ontlaadblokkering"] and self.lp_netladen and self.lp_aan:
            redenen.append("auto laadt van het net")
        sparen = self.spaar_plan(nu)
        # Dreigt de kwartierpiek, dan mag de batterij altijd helpen (behalve voor de auto).
        piek_dreigt = ber["prognose_w"] > self.doel_w(nu) - s["marge_w"]
        bron = s.get("bat_bron", "auto")
        if self.verkopen_actief:
            redenen = []
        elif bron == "batterij":
            pass  # je koos zelf: de batterij levert (alleen de regel voor de auto blijft)
        elif bron == "net" and not piek_dreigt:
            redenen.append("je koos: huis van het net")
        elif not piek_dreigt:
            # Ondergrens: onder 'Batterij levert tot' blijft de rest als reserve voor een piek (2 % marge tegen pendelen).
            grens_soc = s["bat_min_soc"] + (2 if self.ontlaad_reden.startswith("batterij op minimum") else 0)
            if self.soc is not None and s["bat_min_soc"] > 0 and self.soc <= grens_soc:
                redenen.append(f"batterij op minimum ({s['bat_min_soc']:.0f} %)")
            if self.neg_nu:
                redenen.append("negatieve prijs: stroom van het net is nu het goedkoopst")
            elif sparen["blokkeren"]:
                redenen.append("sparen voor de dure uren")
        wil_blok = bool(redenen)
        ontl = self.ent.get("entiteit_batterij_max_ontladen")
        # Elke minuut de echte waarde op de omvormer nalezen: staat die anders dan Kwartiermeester denkt
        # (bv. na een herstart, een mislukte opdracht of handmatig in FusionSolar), dan corrigeert de stap hieronder.
        if ontl and not self.ha.droog and nu - getattr(self, "_ontlaad_gecontroleerd", 0.0) >= 60:
            self._ontlaad_gecontroleerd = nu
            try:
                werkelijk_blok = self.ha.getal(ontl) < 50
                if werkelijk_blok != self.ontlaad_geblokkeerd:
                    self.gebeurtenis("Batterij: max. ontlaadvermogen op de omvormer stond " +
                                     ("op 0 W terwijl ontladen mocht – rechtgezet" if werkelijk_blok
                                      else "open terwijl ontladen tegengehouden moest worden – rechtgezet"))
                    self.ontlaad_geblokkeerd = werkelijk_blok
            except Exception as e:  # noqa: BLE001
                log.info("Max. ontlaadvermogen nalezen: %s", e)
        if ontl and wil_blok != self.ontlaad_geblokkeerd:
            waarde = 0 if wil_blok else (self.ontlaad_max or 5000)
            self.ha.dienst("number", "set_value", {"entity_id": ontl, "value": waarde})
            self.ontlaad_geblokkeerd = wil_blok
            self.gebeurtenis(f"Batterij ontladen tegengehouden ({redenen[0]})" if wil_blok
                             else "Batterij ontladen weer toegestaan")
            if "sparen" in (redenen[0] if redenen else ""):
                self.melding("batterij", "🔋 Batterij spaart voor later", sparen["uitleg"], wacht_s=4 * 3600)
        self.ontlaad_reden = redenen[0] if (wil_blok and ontl) else ""

        toegestaan = self._batterij_toegestaan_laden(ber)

        # 2. Goedkoop netladen (Huawei forcible charge)
        prijs = self.prijs_nu(nu)
        doel_soc, _ = self.bat_doel_effectief(nu)
        nu_laden = bool(s.get("bat_netladen_nu"))
        if nu_laden:
            # Zelf gekozen: nu laden, ongeacht de prijs, tot 'Laden tot' (zonder verlaging door de zon).
            doel_soc = s["bat_doel_soc"]
            if self.soc is not None and self.soc >= doel_soc - 0.5:
                s["bat_netladen_nu"] = nu_laden = False
                self.settings_bestand.bewaren(s)
                self.gebeurtenis(f"Batterij nu laden klaar: {self.soc:.0f} % bereikt")
                self.melding("batterij", "🔋 Batterij opgeladen", f"Van het net geladen tot {self.soc:.0f} %, zoals gevraagd.")
        self._bat_voorstel_melden(nu)
        wil_netladen = bool(
            (nu_laden or (s["bat_netladen"] and prijs is not None and kwartier_start(nu) in self.bat_laad_kwartieren(nu)))
            and self.soc is not None and self.soc < doel_soc and self.batterij_device
            and not self.verkopen_actief)  # nooit tegelijk: de ene opdracht annuleert de andere op de omvormer
        vermogen = int(toegestaan or 0)
        if self.netladen_max_w:  # nooit meer vragen dan de omvormer van het net kan laden
            vermogen = min(vermogen, self.netladen_max_w)
        if wil_netladen and vermogen >= 300 and not self.stoppen:
            vernieuwen = self.netladen_actief and nu - self.netladen_laatst >= GEDWONGEN_VERNIEUW_S
            if (not self.netladen_actief or vernieuwen or abs(vermogen - self.netladen_vermogen) >= 300) \
                    and nu - self.netladen_laatst >= 60:
                # Met een duur i.p.v. een SoC-doel: zonder vernieuwing stopt de omvormer zelf na GEDWONGEN_DUUR_MIN.
                # Het doel bewaakt Kwartiermeester zelf (wil_netladen wordt onwaar zodra de SoC het doel haalt).
                self.ha.dienst("huawei_solar", "forcible_charge", {
                    "device_id": self.batterij_device, "duration": GEDWONGEN_DUUR_MIN,
                    "power": vermogen})
                if not self.netladen_actief:
                    hervat = nu - (self.netladen_onderbroken or 0) < 15 * 60
                    self.netladen_onderbroken = None
                    waarom = "zelf gekozen: nu laden" if nu_laden else (self.bat_laad_reden or "goedkoopste kwartieren")
                    prijs_txt = f"prijs {prijs:.3f}, " if prijs is not None else ""
                    self.gebeurtenis(f"Batterij netladen {'hervat' if hervat else 'start'}: {vermogen} W ({prijs_txt}{waarom})")
                    if not hervat:  # na een herstart van de add-on niet opnieuw melden
                        if nu_laden:
                            self.melding("batterij", "🔋 Batterij laadt van het net",
                                         f"Zoals gevraagd: laadt nu tot {int(doel_soc)} %, binnen je piekbudget.")
                        else:
                            self.melding("batterij", "🔋 Batterij laadt goedkoop",
                                         f"Laadt van het net tot ± {self.bat_laad_tot(nu)} % aan € {prijs:.3f}/kWh.".replace(".", ",", 1))
                self.netladen_actief, self.netladen_vermogen, self.netladen_laatst = True, vermogen, nu
        elif self.netladen_actief and (not wil_netladen or nu - self.netladen_laatst >= 60):
            if wil_netladen:
                soort = "piek"
            elif self.soc is not None and self.soc >= doel_soc - 0.5:
                soort = "doel"
            else:
                soort = "prijs"
            self._netladen_stoppen({"piek": "piekbudget vol", "doel": f"doel {int(doel_soc)} % bereikt",
                                    "prijs": "goedkoop moment voorbij"}[soort], soort)

        # 3. Max. laadvermogen begrenzen (ook voor laden met zon)
        if nummer and toegestaan is not None and nu - self.batt_laatst_geschreven >= 20:
            huidig = self.ha.getal(nummer)
            self.batt_limiet_huidig = huidig
            if abs(toegestaan - huidig) >= 200:
                self.ha.dienst("number", "set_value", {"entity_id": nummer, "value": toegestaan})
                self.batt_limiet_huidig = toegestaan
            self.batt_laatst_geschreven = nu

    def _verkopen_sturen(self, nu):
        s = self.settings
        inj = self.injprijs_nu(nu)
        wil = bool(s.get("bat_verkopen") and s.get("inj_actief") and inj is not None and self.batterij_device
                   and self.soc is not None and not self.netladen_actief and not self.lp_netladen
                   and inj - s.get("bat_slijtage", 0.0) >= s["bat_verkoop_drempel"]
                   and self.soc > s["bat_verkoop_min_soc"] + (0 if self.verkopen_actief else 2))
        wil = wil and not self.stoppen
        vernieuwen = self.verkopen_actief and nu - self.verkopen_laatst >= GEDWONGEN_VERNIEUW_S
        if wil and (not self.verkopen_actief or vernieuwen):
            vermogen = int(min(self.ontlaad_max or 5000, 5000))
            # Met een duur: valt Kwartiermeester weg, dan stopt de omvormer zelf. De ondergrens bewaakt
            # Kwartiermeester (wil wordt onwaar zodra de SoC bij bat_verkoop_min_soc komt).
            self.ha.dienst("huawei_solar", "forcible_discharge", {
                "device_id": self.batterij_device, "duration": GEDWONGEN_DUUR_MIN, "power": vermogen})
            self.verkopen_laatst = nu
            if not self.verkopen_actief:
                self.verkopen_actief = True
                tekst = (f"Injectieprijs € {inj:.3f}/kWh: de batterij levert tot {s['bat_verkoop_min_soc']} % aan het net "
                         f"(nu {self.soc:.0f} %).").replace(".", ",", 1)
                self.gebeurtenis("Batterij verkoopt: " + tekst)
                self.melding("batterij", "💶 Batterij verkoopt aan het net", tekst, wacht_s=3600)
        elif not wil and self.verkopen_actief:
            # Pas 'gestopt' als de omvormer de stop ook echt aanvaardde; anders opnieuw proberen.
            if self._gedwongen_stoppen():
                self.verkopen_actief = False
                self.gebeurtenis("Batterij verkoopt niet meer" + (f" (nu {self.soc:.0f} %)" if self.soc is not None else ""))

    def huis_kwh_per_kwartier(self, nu):
        """Gemiddeld huisverbruik per kwartier (zonder auto) over de laatste 7 dagen."""
        t, w = self._huis_cache
        if w is not None and nu - t < 3600:
            return w
        vanaf = lokale_tijd(nu - 8 * 86400, "%Y-%m-%d")
        vandaag = lokale_tijd(nu, "%Y-%m-%d")
        dagen = [d for d in self.db.kosten_dagen(vanaf) if d["dag"] != vandaag and (d.get("verbruik_kwh") or 0) > 1]
        if dagen:
            w = sum(max((d.get("verbruik_kwh") or 0) - (d.get("auto_kwh") or 0), 0) for d in dagen) / len(dagen) / 96
        w = min(max(w or 0.12, 0.05), 1.5)
        self._huis_cache = (nu, w)
        return w

    def spaar_plan(self, nu):
        """Moet de batterij nu wachten met ontladen, zodat ze genoeg heeft voor de duurste kwartieren
        tot de volgende keer dat ze (goedkoop of met zon) bijlaadt?"""
        cache = getattr(self, "_spaar_cache", None)
        if cache and nu - cache[0] < 60:
            return cache[1]
        s = self.settings
        uit = {"blokkeren": False, "uitleg": "", "dure": []}
        if not s.get("bat_sparen"):
            uit["uitleg"] = "Sparen voor dure uren staat uit."
        elif self.soc is None or not self.ent.get("entiteit_batterij_max_ontladen"):
            uit["uitleg"] = "Kan niet sparen: batterijniveau of max. ontlaadvermogen niet gevonden."
        else:
            q0 = kwartier_start(nu)
            laad = sorted(q for q in self.bat_laad_kwartieren(nu) if q > q0)
            # Tot de volgende laadbeurt van het net; is er geen, dan over alle bekende prijzen (max. 48 u),
            # zodat een duurdere avond morgen niet buiten beeld valt.
            eind = min(laad[0] if laad else nu + 48 * 3600, nu + 48 * 3600)
            reeks = [(q, self.allin(p)) for q, p in self.prijzen.reeks(q0, eind)]
            reeks = [(q, p) for q, p in reeks if p is not None]
            if len(reeks) < 4:
                uit["uitleg"] = "Wacht op prijzen."
            else:
                cap = s["batterij_capaciteit_kwh"]
                beschikbaar = max(self.soc - s["bat_min_soc"], 0) / 100 * cap * 0.95
                try:  # wat de zon tot het einde van die periode nog in de batterij steekt
                    zon = self.zon_kwh_tussen(nu, eind)
                except Exception:  # noqa: BLE001
                    zon = 0.0
                beschikbaar += (zon or 0.0) * s["zon_aandeel_batterij"] / 100
                # Verbruik per kwartier volgens je eigen profiel per uur van de dag (of het daggemiddelde)
                nodig = {q: self.huis_kwh_op(q, nu) for q, _ in reeks}
                dure, rest = [], beschikbaar
                for q, p in sorted(reeks, key=lambda x: -x[1]):
                    if rest < nodig[q] * 0.5:
                        break
                    dure.append((q, p))
                    rest -= nodig[q]
                n = len(dure)
                uit["profiel"] = self.huis_profiel_info()
                if n >= len(reeks):
                    uit["uitleg"] = "Genoeg in de batterij voor alle uren tot de volgende laadbeurt: niet sparen."
                elif n <= 0:
                    # Op of onder het ingestelde minimum: de rest blijft achter (alleen bij een dreigende piek levert ze).
                    uit["blokkeren"] = True
                    uit["uitleg"] = (f"Batterij op het minimum ({self.soc:.0f} %, ingesteld {s['bat_min_soc']:.0f} %): "
                                     "de rest blijft als reserve voor een dreigende kwartierpiek.")
                else:
                    grens = min(p for _, p in dure)
                    p_nu = reeks[0][1]
                    uit["dure"] = sorted(q for q, _ in dure)
                    eerste = uit["dure"][0]
                    if q0 in uit["dure"]:
                        uit["uitleg"] = f"Nu een duur kwartier ({p_nu:.3f} €/kWh): de batterij levert.".replace(".", ",", 1)
                    elif (p_nu <= grens * (1 - s["bat_spaar_verschil"] / 100)
                          or (getattr(self, "_spaar_bezig", False) and p_nu < grens)):
                        # Eenmaal aan het sparen blijft het sparen tot het eerste dure kwartier,
                        # ook als de prijs intussen wat stijgt (anders gaat het in- en uit).
                        uit["blokkeren"] = True
                        komma = lambda x: f"{x:.3f}".replace(".", ",")
                        dag = "" if datetime.fromtimestamp(eerste).date() == datetime.fromtimestamp(nu).date() else "morgen "
                        uit["uitleg"] = (f"Spaart de batterij ({self.soc:.0f} %) tot {dag}"
                                         f"{lokale_tijd(eerste, '%H:%M')}, dan begint de dure periode: nu kost stroom "
                                         f"{komma(p_nu)}, dan {komma(grens)} €/kWh of meer.")
                    else:
                        uit["uitleg"] = "Prijs nu ligt dicht bij de dure uren: de batterij levert gewoon."
        self._spaar_bezig = bool(uit.get("blokkeren"))
        self._spaar_cache = (nu, uit)
        self.spaar_info = uit
        return uit

    def zon_kwh_tussen(self, van, tot, ruw=False):
        """Verwachte zonne-opbrengst (kWh) tussen twee tijdstippen. Gebruikt de detailvoorspelling van Solcast
        (detailedForecast) of een 'watts'-attribuut als die er is, anders een dagcurve over de dagtotalen."""
        s = self.settings
        punten = []
        for ent in (s.get("zon_entiteit_vandaag_rest"), s.get("zon_entiteit_morgen")):
            if not ent:
                continue
            try:
                attr = self.ha.toestand(ent).get("attributes") or {}
            except Exception:  # noqa: BLE001
                continue
            for r in attr.get("detailedForecast") or attr.get("detailedHourly") or []:
                try:
                    t = datetime.fromisoformat(str(r["period_start"]).replace("Z", "+00:00")).timestamp()
                    punten.append((t, float(r.get("pv_estimate", 0)) * 1000))
                except (KeyError, ValueError, TypeError):
                    pass
            for t_str, w in (attr.get("watts") or {}).items():
                try:
                    punten.append((datetime.fromisoformat(str(t_str).replace("Z", "+00:00")).timestamp(), float(w)))
                except (ValueError, TypeError):
                    pass
        self._zon_detail = bool(punten)
        if punten:
            punten = sorted(set(punten))
            # Per uur bijgesteld als dat geleerd is (zie zon_uurfactoren), anders met één factor voor de dag.
            uurf = None if ruw or not s.get("zon_correctie", True) else self.zon_uurfactoren()
            dagf = 1.0 if ruw else self.zon_factor()
            kwh = 0.0
            for (t0, w0), (t1, _) in zip(punten, punten[1:] + [(punten[-1][0] + 1800, 0)]):
                a, b = max(t0, van), min(t1, tot)
                if b > a:
                    f = uurf.get(datetime.fromtimestamp(a).hour, dagf) if uurf else dagf
                    kwh += w0 * (b - a) / 3600 / 1000 * f
            return kwh
        # Geen detail: dagtotaal verdelen over een boog van 8 tot 18 u
        def deel(dag_ts, totaal_kwh, a, b):
            begin = datetime.fromtimestamp(dag_ts).replace(hour=8, minute=0, second=0).timestamp()
            einde = begin + 10 * 3600
            a, b = max(a, begin), min(b, einde)
            if b <= a or not totaal_kwh:
                return 0.0
            f = lambda t: (1 - math.cos(math.pi * (t - begin) / (einde - begin))) / 2
            return totaal_kwh * (f(b) - f(a))
        nu = time.time()
        einde_vandaag = datetime.fromtimestamp(nu).replace(hour=23, minute=59).timestamp()
        rest_curve = deel(nu, 1.0, nu, einde_vandaag)
        kwh = (self.zon_vandaag_rest or 0.0) * (deel(nu, 1.0, van, min(tot, einde_vandaag)) / rest_curve) if rest_curve > 0 else 0.0
        if tot > einde_vandaag and self.zon_morgen:
            kwh += deel(nu + 86400, self.zon_morgen, max(van, einde_vandaag), tot)
        return kwh

    def bat_doel_effectief(self, nu):
        """Laaddoel voor netladen, verlaagd met wat de zon naar verwachting nog levert."""
        s = self.settings
        doel = s["bat_doel_soc"]
        uur = datetime.fromtimestamp(nu).hour
        zon = self.zon_vandaag_rest if uur < 14 else self.zon_morgen
        if zon is None:
            return doel, None
        verwacht = zon * s["zon_aandeel_batterij"] / 100 / max(s["batterij_capaciteit_kwh"], 1) * 100
        return int(round(min(max(doel - verwacht, 10), doel))), round(zon, 1)

    def prijzen_bijwerken(self, nu):
        s = self.settings
        ent = s.get("prijs_entiteit")
        if s.get("prijs_bron") == "ha" and ent:
            if nu - self.prijzen.laatst_opgehaald >= 300:
                self._prijzen_uit_ha(ent)
            self.prijzen.bron = "Home Assistant"
            return
        if self.prijzen.nodig(nu):
            self.prijzen.ophalen()
            self.prijzen.bron = "EPEX (energy-charts.info)"
            if self.prijzen.fout and ent:
                self._prijzen_uit_ha(ent)
        # Prijzen van morgen nog niet binnen? Na 13.30 u ook de prijssensor proberen
        if ent and datetime.fromtimestamp(nu).hour * 60 + datetime.fromtimestamp(nu).minute >= 810 \
                and not self.prijzen_morgen(nu) and nu - getattr(self, "_ha_morgen_poging", 0) >= 600:
            self._ha_morgen_poging = nu
            voor = self.prijzen.bron
            self._prijzen_uit_ha(ent)
            if self.prijzen_morgen(nu):
                self.prijzen.bron = (voor or "EPEX") + f" + morgen uit {ent}"
                self.gebeurtenis(f"Prijzen van morgen gelezen uit {ent}")

    def prijzen_morgen(self, nu):
        morgen_middag = kwartier_start(volgende_vertrek(nu, "00:00") + 12 * 3600)
        return self.prijzen.epex_op(morgen_middag) is not None

    def _prijzen_uit_ha(self, ent):
        try:
            n = self.prijzen.uit_home_assistant(self.ha.toestand(ent))
            self.prijzen.bron = f"Home Assistant ({ent})"
            log.info("Prijzen uit %s: %d kwartieren", ent, n)
        except Exception as e:  # noqa: BLE001
            self.prijzen.fout = f"Prijzen uit {ent} lezen mislukt: {e}"
            self.prijzen.laatst_opgehaald = time.time()

    def automatisch_zoeken(self, alles_vervangen=False):
        """Zoekt laadpaal, wagens, prijssensor en zonnevoorspelling en vult lege velden in."""
        with self.lock:
            s = self.settings
            try:
                voorstel = zoeker.zoeken(zoeker.lees(self.ha))
            except Exception as e:  # noqa: BLE001
                self.zoek_rapport = {"tijd": time.time(), "fout": f"Zoeken mislukt: {e}", "gevonden": [], "ingevuld": []}
                log.warning(self.zoek_rapport["fout"])
                return self.zoek_rapport
            gevonden, ingevuld = [], []

            def zet(sleutel, waarde, label):
                if not waarde:
                    return
                gevonden.append(f"{label}: {waarde}")
                if alles_vervangen or not s.get(sleutel):
                    if s.get(sleutel) != waarde:
                        s[sleutel] = waarde
                        ingevuld.append(f"{label}: {waarde}")

            lp = voorstel.get("laadpaal")
            if lp:
                nieuw_paal = not s.get("lp_entiteit_stroom")
                gevonden.append(f"Laadpaal: {lp['naam']}")
                zet("lp_entiteit_stroom", lp["lp_entiteit_stroom"], "Laadstroom")
                zet("lp_entiteit_vermogen", lp["lp_entiteit_vermogen"], "Laadvermogen")
                zet("lp_entiteit_verbonden", lp["lp_entiteit_verbonden"], "Auto verbonden")
                zet("lp_entiteit_schakelaar", lp["lp_entiteit_schakelaar"], "Laden aan/uit")
                if lp.get("lp_entiteit_fasen"):
                    zet("lp_entiteit_fasen", lp["lp_entiteit_fasen"], "Fasen wisselen")
                    for k in ("lp_fasen_optie_1", "lp_fasen_optie_3"):
                        if lp.get(k) and (alles_vervangen or s.get("lp_entiteit_fasen") == lp["lp_entiteit_fasen"]):
                            s[k] = lp[k]
                if lp.get("lp_entiteit_veilige_stroom") and (alles_vervangen or not s.get("lp_entiteit_veilige_stroom")):
                    s["lp_entiteit_veilige_stroom"] = lp["lp_entiteit_veilige_stroom"]
                    ingevuld.append(f"Veilige stroom laadpaal: {lp['lp_entiteit_veilige_stroom']}")
                if lp.get("lp_max_a") and (nieuw_paal or alles_vervangen) and 6 <= lp["lp_max_a"] <= 63:
                    s["lp_max_a"] = lp["lp_max_a"]
                    ingevuld.append(f"Maximale stroom: {lp['lp_max_a']} A")
            bekend = {v.get("soc_entiteit") for v in s.get("voertuigen") or []}
            nieuwe = [w for w in voorstel.get("wagens", []) if w["soc_entiteit"] not in bekend]
            for w in voorstel.get("wagens", []):
                gevonden.append(f"Wagen: {w['naam']} ({w['soc_entiteit']})")
                for v in s.get("voertuigen") or []:
                    if v.get("soc_entiteit") != w["soc_entiteit"]:
                        continue
                    for veld, label in (("bereik_entiteit", "Bereik"), ("km_entiteit", "Kilometerstand"),
                                        ("laaddoel_entiteit", "Laaddoel in de wagen"), ("klimaat_entiteit", "Voorverwarmen")):
                        if w.get(veld) and (alles_vervangen or not v.get(veld)):
                            v[veld] = w[veld]
                            ingevuld.append(f"{label} {v['naam']}: {w[veld]}")
            if nieuwe:
                namen = [v["naam"] for v in s.get("voertuigen") or []]
                for w in nieuwe:
                    naam, i = w["naam"], 2
                    while naam in namen:  # twee keer dezelfde naam (bv. twee Smart #1)
                        naam, i = f"{w['naam']} ({i})", i + 1
                    namen.append(naam)
                    w = {k: v for k, v in w.items() if k != "apparaat"}
                    w["naam"] = naam
                    s["voertuigen"] = (s.get("voertuigen") or []) + [w]
                    ingevuld.append(f"Wagen toegevoegd: {naam}")
                s["voertuigen"] = self._voertuigen_normaliseren(s["voertuigen"])
                if not s.get("actief_voertuig"):
                    s["actief_voertuig"] = s["voertuigen"][0]["id"]
            zet("prijs_entiteit", voorstel.get("prijs"), "Prijssensor (reserve)")
            taken = list(s.get("taken") or [])
            veranderd = False
            for toestel in voorstel.get("toestellen", []):
                gevonden.append(f"{toestel['naam']}: {toestel['sensor']}")
                bestaand = next((t for t in taken if t["naam"].lower() == toestel["naam"].lower()), None)
                if bestaand and (alles_vervangen or not bestaand.get("vermogen_sensor")):
                    bestaand["vermogen_sensor"] = toestel["sensor"]
                    ingevuld.append(f"{toestel['naam']}: vermogen uit {toestel['sensor']}")
                    veranderd = True
                elif not bestaand:
                    taken.append({**toestel["standaard"], "naam": toestel["naam"], "vermogen_sensor": toestel["sensor"]})
                    ingevuld.append(f"Toestel toegevoegd: {toestel['naam']}")
                    veranderd = True
            if veranderd:
                s["taken"] = self._taken_normaliseren(taken)
            zet("entiteit_pv", voorstel.get("pv"), "Zonnepanelen nu")
            for sleutel, label in (("teller_afname", "Teller afname"), ("teller_injectie", "Teller injectie"),
                                   ("teller_zon", "Teller zonnepanelen"), ("teller_batt_laad", "Teller batterij laden"),
                                   ("teller_batt_ontlaad", "Teller batterij ontladen")):
                zet(sleutel, (voorstel.get("tellers") or {}).get(sleutel), label)
            if voorstel.get("net_afname"):
                zet("entiteit_net_afname", voorstel["net_afname"], "Afname van het net")
                zet("entiteit_net_injectie", voorstel.get("net_injectie"), "Injectie naar het net")
            zet("entiteit_gas", voorstel.get("gas"), "Gasmeter")
            zet("zon_entiteit_vandaag_rest", voorstel.get("zon_vandaag"), "Zon rest vandaag")
            zet("zon_entiteit_morgen", voorstel.get("zon_morgen"), "Zon morgen")
            if ingevuld:
                self.settings_bestand.bewaren(s)
                self.fasen_gelezen = False
                self.prijzen.laatst_opgehaald = 0.0
                self.gebeurtenis(f"Automatisch gevonden en ingevuld: {len(ingevuld)} instelling(en)")
            self.zoek_rapport = {"tijd": time.time(), "fout": None, "gevonden": gevonden, "ingevuld": ingevuld}
            return self.zoek_rapport

    def taak_planning(self, nu):
        """Goedkoopste starttijd per toestel binnen de bekende prijzen en het tijdvenster."""
        s = self.settings
        uit = []
        reeks = [(q, self.allin(p)) for q, p in self.prijzen.reeks(kwartier_start(nu), nu + 36 * 3600)]
        prijs_van = dict(reeks)
        for t in s.get("taken") or []:
            if not t.get("actief"):
                continue
            n = max(int(math.ceil(t["duur_min"] / 15)), 1)
            beste, nu_gem = None, None
            for i, (q, _) in enumerate(reeks):
                blok = [prijs_van.get(q + k * KWARTIER) for k in range(n)]
                if any(b is None for b in blok):
                    break
                gem = sum(blok) / n
                if i == 0:
                    nu_gem = gem
                start = datetime.fromtimestamp(q)
                einde = datetime.fromtimestamp(q + n * KWARTIER)
                def binnen(d, van, tot):
                    m = d.hour * 60 + d.minute
                    a = int(van[:2]) * 60 + int(van[3:]); b = int(tot[:2]) * 60 + int(tot[3:])
                    return (a <= m <= b) if a <= b else (m >= a or m <= b)
                if not (binnen(start, t["niet_voor"], t["klaar_tegen"]) and binnen(einde, t["niet_voor"], t["klaar_tegen"])):
                    continue
                if beste is None or gem < beste[1] - 1e-6:
                    beste = (q, gem)
            if beste:
                kwh = t["vermogen_w"] / 1000 * t["duur_min"] / 60
                uit.append({"id": t["id"], "naam": t["naam"], "start": beste[0], "einde": beste[0] + n * KWARTIER,
                            "gem_prijs": round(beste[1], 4),
                            "besparing": round((nu_gem - beste[1]) * kwh, 2) if nu_gem is not None else None,
                            "nu": beste[0] <= nu < beste[0] + KWARTIER})
        return uit

    def _taken_melden(self, nu):
        if self.vakantie_aan():
            return
        for p in self.taak_planning(nu):
            taak = next((t for t in self.settings.get("taken") or [] if t["id"] == p["id"]), None)
            if not taak or not taak.get("melden") or not p["nu"]:
                continue
            sleutel = f"{p['id']}:{p['start']}"
            if sleutel in getattr(self, "_taak_gemeld", set()):
                continue
            self._taak_gemeld = getattr(self, "_taak_gemeld", set()) | {sleutel}
            prijs_txt = f"{p['gem_prijs']:.3f}".replace(".", ",")
            tekst = (f"Nu is het goedkoopste moment voor de {p['naam'].lower()}: gemiddeld € {prijs_txt}/kWh "
                     f"tot {lokale_tijd(p['einde'])}.")
            self.melding("taken", f"🧺 Start de {p['naam'].lower()}", tekst, wacht_s=0, dringend=False)

    def _bat_reeks(self, nu):
        reeks = [(q, self.allin(p)) for q, p in self.prijzen.reeks(kwartier_start(nu), nu + 36 * 3600)]
        return [(q, p) for q, p in reeks if p is not None]

    def _bat_grens(self, nu):
        """Maximumprijs per kwartier. Geldt niet als je ze (tijdelijk of altijd) losliet."""
        s = self.settings
        tot = float(s.get("bat_prijsgrens_toestaan_tot") or 0)
        van = float(s.get("bat_prijsgrens_toestaan_van") or 0)
        if s.get("bat_prijsgrens_modus", "vraag") == "negeren":
            return lambda q: 99.0
        return lambda q: 99.0 if van <= q < tot else s["bat_prijsgrens"]

    def _bat_plan(self, nu, reeks, grens_van, kamer=None):
        """Slim netladen: welke kwartieren, hoeveel kWh. grens_van(q) = maximumprijs voor kwartier q;
        kamer = {q: W vrij onder het piekdoel} bij samen plannen (None = zelf bepalen)."""
        s = self.settings
        factor = 1 - s.get("bat_min_verschil", 25) / 100
        slijtage = s.get("bat_slijtage", 0.0)
        samen = self.samen_aan()
        # Het vermogen waarmee echt geladen kan worden: ook de grens van de omvormer voor laden van het net.
        vermogen = s["batterij_max_w"]
        if not samen:
            vermogen = min(vermogen, self.doel_w(nu) - s["marge_w"] - 1000)
        if self.netladen_max_w:
            vermogen = min(vermogen, self.netladen_max_w)
        vermogen = max(vermogen, 500)
        if samen:  # per kwartier wat er naast je huis en de auto nog vrij is
            if kamer is None:
                kamer = self.samen_kamer_batterij(nu)
            w_van = {q: min(vermogen, kamer.get(q, 0.0)) for q, _ in reeks}
            w_van = {q: w for q, w in w_van.items() if w >= planner.BAT_MIN_W}
        else:      # vast vermogen, niet in de kwartieren van het laadplan
            w_van = {q: vermogen for q, _ in reeks if q not in self.plan_kwartieren}
        kandidaten = []
        for i, (q, p) in enumerate(reeks):
            later = [pp for qq, pp in reeks[i + 1:] if qq <= q + 24 * 3600]  # 24 u: vanuit de nacht ook de avondpiek van de volgende dag
            if later and p + slijtage <= max(later) * factor and p <= grens_van(q) \
                    and q in w_van:
                kandidaten.append((p, q))
        doel, _ = self.bat_doel_effectief(nu)
        soc = self.soc if self.soc is not None else 0
        cap = s["batterij_capaciteit_kwh"]
        ruimte_kwh = max(doel - soc, 0) / 100 * cap / 0.95
        volgorde = [q for _, q in sorted(kandidaten, key=lambda x: (round(x[0], 3), -x[1]))]
        if samen and self._bat_bezig in volgorde and self._bat_bezig == kwartier_start(nu):
            volgorde.sort(key=lambda q: q != self._bat_bezig)  # een begonnen kwartier afmaken

        def kies(kwh):
            """De goedkoopste kwartieren tot er genoeg kWh in past (bij gelijke prijs de laatste)."""
            gekozen, som = set(), 0.0
            for q in volgorde:
                if kwh <= 0.05 or som >= kwh - 1e-6:
                    break
                gekozen.add(q)
                som += w_van[q] / 4000
            return gekozen
        nodig_kwh, reden, dure_gem = ruimte_kwh, "", None
        uit = kies(nodig_kwh)
        if kandidaten:
            # Alleen bijladen wat je huis ook echt verbruikt in kwartieren die duur genoeg zijn om het
            # netladen te verantwoorden (één duur kwartier rechtvaardigt geen volle batterij).
            goedkoopst = min(p for p, _ in kandidaten)
            drempel = (goedkoopst + slijtage) / factor
            nu_q = kwartier_start(nu)
            # Een paar keer rekenen: hoeveel nodig is, hangt af van wanneer er geladen wordt (tot dan levert
            # de batterij nog aan het huis), en wanneer er geladen wordt, hangt af van hoeveel nodig is.
            # (bij gelijke prijs liever later laden: dichter bij de dure uren, minder lang 'stilstaan')
            eerste = min(q for _, q in kandidaten)
            for _ in range(4):
                dure = [(self.huis_kwh_op(q, nu), p) for q, p in reeks if eerste < q <= eerste + 24 * 3600 and p >= drempel]
                ruw_kwh = sum(k for k, _ in dure)
                dure_gem = (sum(k * p for k, p in dure) / ruw_kwh) if ruw_kwh > 0 else None
                dure_kwh = ruw_kwh * getattr(self, "leer_factor", 1.0)  # zelflerend: bijgesteld na elke nacht
                in_batterij = max(soc - s["bat_min_soc"], 0) / 100 * cap * 0.95
                if s.get("bat_bron", "auto") != "net":  # bij 'Huis gebruikt: Net' levert ze tussendoor niet
                    tussendoor = sum(self.huis_kwh_op(q, nu) for q, _ in reeks if nu_q <= q < eerste)
                    in_batterij = max(in_batterij - tussendoor, 0)
                nodig_kwh = min(ruimte_kwh, max(dure_kwh - in_batterij, 0) / 0.95)
                uit = kies(nodig_kwh)
                if not uit or min(uit) == eerste:
                    break
                eerste = min(uit)
            reden = (f"{nodig_kwh:.1f} kWh nodig voor de kwartieren vanaf {drempel:.3f} €/kWh "
                     f"({dure_kwh:.1f} kWh verbruik, {in_batterij:.1f} kWh nog in de batterij bij het laden)")
        plan = None
        if uit:
            # Wat er echt geladen wordt (voor de uitleg): niet het doel, maar wat de dure uren nodig hebben.
            kwh = min(nodig_kwh, sum(w_van[q] for q in uit) / 4000)
            plan = {"kwh": round(kwh, 1), "tot": int(round(min(doel, soc + kwh * 0.95 / max(cap, 1) * 100))),
                    "dure_gem": dure_gem}
            # Kleine gaten (max. 45 min) opvullen als die kwartieren nauwelijks duurder zijn,
            # zodat de batterij in één blok laadt i.p.v. telkens te starten en te stoppen.
            prijs_van = dict(reeks)
            grens = max(prijs_van[q] for q in uit) + 0.01
            gekozen = sorted(uit)
            for a_, b_ in zip(gekozen, gekozen[1:]):
                gat = range(a_ + KWARTIER, b_, KWARTIER)
                if 0 < len(gat) <= 3 and all(prijs_van.get(q, 99) <= min(grens, grens_van(q)) for q in gat) \
                        and (not samen or all(q in w_van for q in gat)):
                    uit.update(gat)
            plan["w"] = {q: w_van.get(q, vermogen) for q in uit}
            plan["kwh_alle"] = plan["kwh"]
            plan["waarde"] = kwh * 0.95 * (dure_gem or 0.0)
            if samen:
                # De goedkoopste kwartieren kunnen pas ná de volgende dure uren liggen (bv. 's middags al de nacht
                # erna in beeld): dan ook voor die eerdere dure uren bijladen, als dat op zich al loont.
                vroeg = [(q, p) for q, p in reeks if q < min(uit)]
                v_uit, v_plan, v_reden = self._bat_plan(nu, vroeg, grens_van, kamer) if len(vroeg) > 4 else (None, None, "")
                if v_uit and v_plan:
                    uit |= v_uit
                    plan = {**v_plan, "w": {**plan["w"], **v_plan["w"]},
                            "kwh_alle": round(plan["kwh_alle"] + v_plan["kwh_alle"], 1),
                            "waarde": plan["waarde"] + v_plan["waarde"]}
                    reden = v_reden
        return uit, plan, reden

    def bat_laad_kwartieren(self, nu):
        """Kwartieren waarin de batterij van het net mag laden (max. 1× per minuut herberekend)."""
        cache = getattr(self, "_bat_cache", None)
        if cache and nu - cache[0] < 60:
            return cache[1]
        s = self.settings
        uit = set()
        self.bat_laad_plan = None
        self.bat_voorstel = None
        reeks = self._bat_reeks(nu)
        if s.get("bat_netladen") and reeks:
            if not s.get("bat_slim", True):
                uit = {q for q, p in reeks if p <= s["bat_prijsgrens"]}
                self.bat_laad_plan = None  # zonder 'slim': laden tot het doel
            else:
                nu_q = kwartier_start(nu)
                negeren = s.get("bat_prijsgrens_modus", "vraag") == "negeren"
                grens_van = self._bat_grens(nu)
                uit, plan, reden = self._bat_plan(nu, reeks, grens_van)
                self.bat_laad_reden = reden if uit else ""
                self.bat_laad_plan = plan
                if kwartier_start(nu) in uit:
                    self._bat_bezig = kwartier_start(nu)
                # Voorstel: zou laden lonen als de maximumprijs er niet was? Dan tonen + melden (eenmalig toestaan).
                self.bat_voorstel = None
                if not negeren and s.get("bat_prijsgrens_modus", "vraag") == "vraag":
                    vrij, vplan, _ = self._bat_plan(nu, reeks, lambda q: 99.0)
                    extra = sorted(q for q in vrij - uit if q >= nu_q)
                    if extra and vplan:
                        prijs_van = dict(reeks)
                        # eerste aaneengesloten blok van de extra kwartieren
                        blok = [extra[0]]
                        for q in extra[1:]:
                            if q - blok[-1] > KWARTIER * 4:
                                break
                            blok.append(q)
                        laad = sum(prijs_van[q] for q in blok) / len(blok)
                        kwh = vplan["kwh_alle"] - ((plan or {}).get("kwh_alle") or 0)
                        if self.samen_aan():
                            kwh = min(kwh, sum(vplan["w"].get(q, 0) for q in blok) / 4000)
                        dure = vplan.get("dure_gem")
                        winst = kwh * 0.95 * (dure or 0) - kwh * (laad + s.get("bat_slijtage", 0.0)) if dure else None
                        if kwh >= 0.5 and (winst is None or winst > 0.05):
                            self.bat_voorstel = {"van": blok[0], "tot": blok[-1] + KWARTIER, "prijs": round(laad, 3),
                                                 "dure_prijs": round(dure, 3) if dure else None, "kwh": round(kwh, 1),
                                                 "winst": round(winst, 2) if winst is not None else None,
                                                 "grens": s["bat_prijsgrens"]}
        self._bat_cache = (nu, uit)
        return uit

    def bat_vensters(self, nu):
        """Komende periodes waarin de batterij goedkoop van het net laadt."""
        kw = self.bat_laad_kwartieren(nu)
        vensters, huidig = [], None
        for q, p in self.prijzen.reeks(kwartier_start(nu), nu + 36 * 3600):
            if q not in kw:
                continue
            prijs = self.allin(p)
            if huidig and huidig["tot"] == q:
                huidig["tot"] = q + KWARTIER
                huidig["som"] += prijs
                huidig["n"] += 1
            else:
                huidig = {"van": q, "tot": q + KWARTIER, "som": prijs, "n": 1}
                vensters.append(huidig)
        return [{"van": v["van"], "tot": v["tot"], "gem_prijs": round(v["som"] / v["n"], 3)} for v in vensters[:8]]

    def bat_uitleg(self, nu):
        s = self.settings
        if self.bat_kalibratie == "bezig":
            return ("Huawei controleert de batterij (kalibratie): de omvormer laadt ze volledig op en ontlaadt ze daarna. "
                    "Kwartiermeester stuurt de batterij zolang niet.")
        if s.get("bat_netladen_nu"):
            return (f"Laadt nu van het net tot {s['bat_doel_soc']} %, ongeacht de prijs (binnen je piekbudget)."
                    if self.netladen_actief else f"Nu laden gevraagd tot {s['bat_doel_soc']} % – start binnen een minuut.")
        if not s.get("bat_netladen"):
            return "Goedkoop laden van het net staat uit."
        if not self.batterij_device:
            return "Batterij niet gevonden – netladen kan niet."
        doel, _ = self.bat_doel_effectief(nu)
        if self.netladen_actief:
            return f"Laadt nu van het net (tot {self.bat_laad_tot(nu)} %)."
        if self.soc is not None and self.soc >= doel:
            return f"Laadt niet van het net: batterij staat al op {self.soc:.0f} % (doel {doel} %)."
        if self.prijs_nu(nu) is None:
            return "Wacht op prijzen."
        vensters = self.bat_vensters(nu)
        if not vensters:
            if s.get("bat_slim", True) and self.samen_aan() \
                    and max(self.samen_kamer_batterij(nu).values(), default=0) < planner.BAT_MIN_W:
                return ("Laadt niet van het net: naast het verwachte verbruik van je huis en de auto is er onder je "
                        "piekdoel geen plaats.")
            if s.get("bat_slim", True) and self.bat_voorstel:
                return ("Laadt niet van het net: alle goedkope momenten liggen boven je maximumprijs, "
                        "maar laden loont toch – zie het voorstel hieronder.")
            if s.get("bat_slim", True):
                return (f"Laadt niet van het net: de prijzen liggen te dicht bij elkaar (minder dan "
                        f"{s['bat_min_verschil']} % verschil) of boven je maximumprijs. Netladen zou dan geld kosten.")
            return f"Geen kwartieren onder {s['bat_prijsgrens']:.3f} €/kWh in de bekende prijzen.".replace(".", ",", 1)
        v = vensters[0]
        dag = "vandaag" if lokale_tijd(v["van"], "%d") == lokale_tijd(nu, "%d") else "morgen"
        prijs_txt = f"{v['gem_prijs']:.3f}".replace(".", ",")
        return (f"Volgende laadmoment: {dag} {lokale_tijd(v['van'])}–{lokale_tijd(v['tot'])} "
                f"(gem. € {prijs_txt}/kWh). " + self._laad_hoeveel(nu))

    def _bat_voorstel_melden(self, nu):
        """Laden zou lonen maar ligt boven je maximumprijs: één melding per voorstel, ruim op voorhand."""
        s = self.settings
        t = s.get("bat_prijsgrens_toestaan_tot") or 0
        if t and t <= nu:
            s["bat_prijsgrens_toestaan_tot"] = s["bat_prijsgrens_toestaan_van"] = 0  # eenmalige toestemming voorbij
            self.settings_bestand.bewaren(s)
        if not s.get("bat_netladen") or s.get("bat_prijsgrens_modus", "vraag") != "vraag":
            return
        self.bat_laad_kwartieren(nu)
        v = self.bat_voorstel
        if not v or self._voorstel_gemeld == v["van"]:
            return
        self._voorstel_gemeld = v["van"]
        dag = "vandaag" if lokale_tijd(v["van"], "%d") == lokale_tijd(nu, "%d") else "morgen"
        p = lambda x: f"€ {x:.2f}".replace(".", ",")  # noqa: E731
        tekst = (f"{dag.capitalize()} {lokale_tijd(v['van'])}–{lokale_tijd(v['tot'])} kost stroom ± {p(v['prijs'])}/kWh"
                 + (f", later ± {p(v['dure_prijs'])}/kWh" if v.get("dure_prijs") else "")
                 + f". Dat is boven je maximumprijs ({p(v['grens'])}), maar ± {v['kwh']:.1f} kWh laden loont toch"
                 + (f" (± {p(v['winst'])} goedkoper)" if v.get("winst") else "")
                 + ". Open Kwartiermeester → Batterij en tik 'Toch laden' om het toe te staan.")
        self.gebeurtenis("Batterij: laden loont boven je maximumprijs – " + tekst)
        self.melding("batterij", "🔋 Batterij laden loont – boven je maximumprijs", tekst, wacht_s=0)

    def bat_laad_tot(self, nu):
        """Tot welk niveau netladen naar verwachting gaat: met 'slim' alleen wat de dure uren nodig hebben."""
        self.bat_laad_kwartieren(nu)  # werkt bat_laad_plan bij (max. 1× per minuut)
        if self.settings.get("bat_netladen_nu"):
            return int(self.settings["bat_doel_soc"])
        plan = getattr(self, "bat_laad_plan", None)
        return plan["tot"] if plan else self.bat_doel_effectief(nu)[0]

    def _laad_hoeveel(self, nu):
        plan = getattr(self, "bat_laad_plan", None)
        if plan:
            kwh = f"{plan['kwh']:.1f}".replace(".", ",")
            return f"Laadt dan ± {kwh} kWh, tot ± {plan['tot']} % – genoeg voor de dure uren erna."
        return f"Laadt dan tot {self.bat_doel_effectief(nu)[0]} %."

    def _gedwongen_stoppen(self, opnieuw_na_s=60):
        """Stopt een gedwongen laad- of ontlaadopdracht op de omvormer. Geeft True als de stop aanvaard is.
        Gaat ook in testmodus door (herstellende actie). Na een mislukking pas na opnieuw_na_s weer proberen."""
        if not self.batterij_device:
            return True
        nu = time.time()
        if opnieuw_na_s and nu - self.gedwongen_stop_fout < opnieuw_na_s:
            return False
        try:
            self.ha.dienst("huawei_solar", "stop_forcible_charge", {"device_id": self.batterij_device}, veilig=True)
        except Exception as e:  # noqa: BLE001
            if not self.gedwongen_stop_fout:
                self.gebeurtenis(f"Batterij stoppen mislukt ({e}) – ik probeer het elke minuut opnieuw")
            log.warning("stop_forcible_charge mislukt: %s", e)
            self.gedwongen_stop_fout = nu
            return False
        if self.gedwongen_stop_fout:
            self.gebeurtenis("Batterij stoppen gelukt na een eerdere mislukking")
        self.gedwongen_stop_fout = 0.0
        return True

    def _netladen_stoppen(self, reden, soort="stop", opnieuw_na_s=60):
        """soort: doel (vol), prijs (goedkoop moment voorbij), piek (even pauze) of stop (add-on stopt/uit).
        Geeft True als de omvormer de stop aanvaardde. Lukt dat niet, dan blijft netladen_actief staan
        zodat de volgende stap het opnieuw probeert (en vervalt de opdracht hoe dan ook na GEDWONGEN_DUUR_MIN)."""
        if not self._gedwongen_stoppen(opnieuw_na_s):
            return False
        self.gebeurtenis(f"Batterij netladen gestopt ({reden})")
        niveau = f" Niveau nu {self.soc:.0f} %." if self.soc is not None else ""
        if soort == "doel":
            self.melding("batterij", "🔋 Batterij opgeladen", f"Goedkoop van het net geladen tot {self.soc:.0f} %."
                         if self.soc is not None else "Goedkoop van het net geladen tot het doel.")
        elif soort == "prijs":
            self.melding("batterij", "🔋 Batterij stopt met netladen",
                         "Het goedkope moment is voorbij." + niveau)
        elif soort == "stop":
            self.netladen_onderbroken = time.time()  # bij een herstart gaat het laden stil verder
        self.netladen_actief = False
        self.netladen_vermogen = 0
        self.netladen_laatst = time.time()
        return True

    def batterij_vrijgeven(self, reden, opnieuw_na_s=60):
        """Laat de batterij achter zoals zonder Kwartiermeester: geen gedwongen opdracht, limieten op het maximum.
        Elke stap apart, zodat één fout de rest niet tegenhoudt. Pas 'vrijgegeven' als alles lukte."""
        ok = True
        # Eerst de gedwongen opdracht: die kost geld als ze blijft lopen.
        if self.netladen_actief:
            ok &= self._netladen_stoppen(reden, opnieuw_na_s=opnieuw_na_s)
        if self.verkopen_actief:
            if self._gedwongen_stoppen(opnieuw_na_s):
                self.verkopen_actief = False
            else:
                ok = False
        nummer = self.ent.get("entiteit_batterij_max_laden")
        if nummer:
            try:
                self.ha.dienst("number", "set_value",
                               {"entity_id": nummer, "value": self.settings["batterij_max_w"]}, veilig=True)
                self.batt_limiet_huidig = self.settings["batterij_max_w"]
            except Exception as e:  # noqa: BLE001
                log.warning("Max. laadvermogen terugzetten mislukt: %s", e)
                ok = False
        ontl = self.ent.get("entiteit_batterij_max_ontladen")
        if ontl and self.ontlaad_geblokkeerd:
            try:
                self.ha.dienst("number", "set_value", {"entity_id": ontl, "value": self.ontlaad_max or 5000}, veilig=True)
                self.ontlaad_geblokkeerd = False
            except Exception as e:  # noqa: BLE001
                log.warning("Ontladen vrijgeven mislukt: %s", e)
                ok = False
        if ok:
            self.batt_vrijgegeven = True
            self.gebeurtenis(f"Batterij vrijgegeven ({reden})")
        return ok

    # ------------------------------------------------------- waarschuwen
    def _waarschuwen(self, nu, ber):
        s = self.settings
        if not (s["actief"] and s["waarschuwing"]) or not self.verbonden():
            self.over_sinds = None
            return
        if ber["prognose_w"] > self.doel_w(nu):
            self.over_sinds = self.over_sinds or nu
            if nu - self.over_sinds >= 60 and self.gewaarschuwd_q != self.q_start:
                self.gewaarschuwd_q = self.q_start
                tekst = (f"Verwacht kwartiergemiddelde {ber['prognose_w']} W (doel {self.doel_w(nu)} W). "
                         f"Afname nu {self.net_w:.0f} W. Zet indien mogelijk een groot toestel even uit.")
                self.gebeurtenis("Waarschuwing: piek dreigt")
                self._melden("⚡ Kwartierpiek dreigt", tekst)
        else:
            self.over_sinds = None

    def _stil_nu(self, nu):
        s = self.settings
        if not s.get("m_stil"):
            return False
        def minuten(t):
            u, m = (int(x) for x in t.split(":"))
            return u * 60 + m
        try:
            van, tot = minuten(s["m_stil_van"]), minuten(s["m_stil_tot"])
        except (ValueError, KeyError):
            return False
        d = datetime.fromtimestamp(nu)
        nu_m = d.hour * 60 + d.minute
        return (van <= nu_m < tot) if van < tot else (nu_m >= van or nu_m < tot)

    def melding(self, categorie, titel, tekst, wacht_s=120, dringend=False, wagens=None):
        """Pushmelding naar de gsm voor één onderwerp, met stille uren en zonder spam.
        wagens = de id's waarover het gaat (anders: de wagen aan de laadpaal), voor wie enkel zijn eigen wagen volgt."""
        s = self.settings
        if not s.get("m_" + categorie, False) or not self._gsms():
            return
        if categorie not in ("problemen", "update") and self.vakantie_aan():
            return
        nu = time.time()
        stil = not dringend and self._stil_nu(nu)
        if stil and s.get("m_stil_modus", "stil") == "geen":
            return
        laatst = getattr(self, "_melding_laatst", {})
        if nu - laatst.get(categorie + titel, 0) < wacht_s:
            return
        laatst[categorie + titel] = nu
        self._melding_laatst = laatst
        try:
            self._naar_gsm(titel, tekst, categorie, dringend, stil=stil, wagens=wagens)
        except Exception as e:  # noqa: BLE001
            log.warning("Melding versturen mislukt: %s", e)

    def _gsm_wil(self, dienst, categorie, over=None):
        """Wil deze gsm meldingen over dit onderwerp (en deze wagen)?"""
        if categorie == "test":
            return True
        f = (self.settings.get("gsm_filters") or {}).get(dienst) or {}
        if categorie in (f.get("uit") or []):
            return False
        wagens = f.get("wagens") or []
        if wagens and over:
            return any(w in wagens for w in over)
        if wagens and categorie in ("laadpaal", "auto"):
            wagen = self.voertuig()
            return bool(wagen and wagen["id"] in wagens)
        return True

    def _gsms(self):
        s = self.settings
        lijst = [d for d in s.get("notify_services") or [] if "." in d and d not in GEEN_GSM]
        if not lijst and s.get("notify_service"):
            lijst = [s["notify_service"]]
        return lijst

    def logo_installeren(self):
        """Zet het Kwartiermeester-logo in Home Assistant (www → /local/…), zodat meldingen op de gsm het tonen."""
        for basis in (os.environ.get("CAP_HA_CONFIG", "/homeassistant"), "/config"):
            if not os.path.isdir(basis) or not os.path.exists(os.path.join(basis, "configuration.yaml")):
                continue
            www = os.path.join(basis, "www")
            nieuw_www = not os.path.isdir(www)
            try:
                os.makedirs(os.path.join(www, "kwartiermeester"), exist_ok=True)
                for bron, doel in (("icon-192.png", "logo.png"), ("icon-512.png", "logo-groot.png")):
                    with open(os.path.join(WEB_DIR, bron), "rb") as f, open(os.path.join(www, "kwartiermeester", doel), "wb") as g:
                        g.write(f.read())
                self.logo_url = "/local/kwartiermeester/logo.png"
                self.logo_info = ("nieuw" if nieuw_www else "ok")
                if nieuw_www:
                    self.gebeurtenis("Map www aangemaakt: herstart Home Assistant één keer, dan verschijnt het logo in meldingen")
                return
            except OSError as e:
                self.logo_info = f"fout: {e}"
                log.warning("Logo in Home Assistant zetten mislukt: %s", e)
                return
        self.logo_info = "geen toegang tot de Home Assistant-configuratie"

    def _naar_gsm(self, titel, tekst, categorie="algemeen", dringend=False, stil=False, wagens=None):
        """Pushmelding via de Home Assistant-app naar alle gekozen gsm's, opgemaakt als Kwartiermeester."""
        gsms = [g for g in self._gsms() if self._gsm_wil(g, categorie, wagens)]
        if not gsms:
            return
        data = {
            # Android
            "channel": "Kwartiermeester – dringend" if dringend else "Kwartiermeester – stil" if stil else "Kwartiermeester",
            "importance": "high" if dringend else "low" if stil else "default",
            "group": "kwartiermeester", "tag": f"kwartiermeester-{categorie}",
            "color": "#0f8f7a", "notification_icon": "mdi:lightning-bolt-circle",
            "clickAction": f"/hassio/ingress/{self.addon_slug}", "url": f"/hassio/ingress/{self.addon_slug}",
        }
        if self.logo_url:
            data["icon_url"] = self.logo_url  # groot icoon naast de melding (Android)
            data["attachment"] = {"url": self.logo_url, "content-type": "png", "hide-thumbnail": False}  # iPhone
        if dringend:
            data["push"] = {"interruption-level": "time-sensitive"}
        elif stil:
            data["push"] = {"interruption-level": "passive"}  # iPhone: zonder geluid, gewoon in de lijst
        fouten = []
        for dienst in gsms:
            dom, naam = dienst.split(".", 1)
            try:
                self.ha.dienst(dom, naam, {"title": titel, "message": tekst, "data": data})
            except Exception as e:  # noqa: BLE001
                fouten.append(f"{naam}: {e}")
        if fouten:
            raise RuntimeError("; ".join(fouten))

    def testmelding(self):
        s = self.settings
        if not self._gsms():
            return {"ok": False, "fout": "Kies eerst bij 'Naar je gsm' minstens één telefoon."}
        try:
            self._naar_gsm("Kwartiermeester", "Testmelding: meldingen werken! Zo zien ze er voortaan uit.", "test")
            return {"ok": True, "naar": [d.replace("notify.mobile_app_", "").replace("notify.", "") for d in self._gsms()]}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "fout": str(e)}

    def _zon_batterij_melden(self, nu):
        """Max. één melding per dag als de zon de batterij begint te laden, en één als ze vol is."""
        if self.soc is None or self.batt_w is None:
            return
        dag = lokale_tijd(nu, "%Y-%m-%d")
        sv = self.stroomverdeling() or {}
        zon_naar_batt = (sv.get("zon_naar") or {}).get("batterij", 0)
        if zon_naar_batt > 300 and not self.netladen_actief:
            self._zon_laadt_sinds = getattr(self, "_zon_laadt_sinds", None) or nu
            if nu - self._zon_laadt_sinds >= 300 and self.zon_meldingen.get("start") != dag:
                self.zon_meldingen["start"] = dag
                verwacht = f" Verwachte zon rest van vandaag: {self.zon_vandaag_rest:.1f} kWh.".replace(".", ",", 1) \
                    if self.zon_vandaag_rest else ""
                self.melding("batterij_zon", "☀️ Batterij laadt met zon",
                             f"De batterij laadt met {w_tekst(zon_naar_batt)} zonnestroom en staat op {self.soc:.0f} %."
                             + verwacht, wacht_s=3600)
        else:
            self._zon_laadt_sinds = None
        if self.soc >= 99 and self.zon_meldingen.get("vol") != dag and not self.netladen_actief \
                and self.zon_meldingen.get("start") == dag:
            self.zon_meldingen["vol"] = dag
            zon_te_veel = sv.get("zon_naar", {}).get("net", 0)
            self.melding("batterij_zon", "🔋 Batterij vol met zon",
                         "De batterij is vol (100 %) met zonnestroom." +
                         (f" Er gaat nu {w_tekst(zon_te_veel)} naar het net – een goed moment voor de wasmachine of de auto."
                          if zon_te_veel > 500 else ""), wacht_s=3600)

    def _dagrapport(self, nu):
        s = self.settings
        d = datetime.fromtimestamp(nu)
        dag = d.strftime("%Y-%m-%d")
        if not s.get("m_dagrapport") or d.hour < 21 or (d.hour == 21 and d.minute < 30) \
                or getattr(self, "_dagrapport_dag", None) == dag:
            return
        self._dagrapport_dag = dag
        k = self.kosten or {}
        pieken = [x["gem_w"] for x in self.db.kwartieren(d.replace(hour=0, minute=0, second=0).timestamp())]
        tekst = (f"Hoogste kwartier vandaag: {w_tekst(max(pieken))}" if pieken else "Nog geen kwartieren gemeten") + \
            f"\nVan het net: {k.get('afname_kwh', 0):.1f} kWh – € {k.get('afname_eur', 0):.2f}" + \
            f"\nAuto: {k.get('auto_kwh', 0):.1f} kWh (waarvan {k.get('auto_zon_kwh', 0):.1f} kWh eigen stroom)" + \
            (f"\nBatterij goedkoop geladen: {k.get('batterij_net_kwh', 0):.1f} kWh" if k.get("batterij_net_kwh") else "")
        self.melding("dagrapport", "📅 Dagoverzicht", tekst, dringend=True)

    def _problemen(self, nu):
        if not self.verbonden() and self.laatst_ok and nu - self.laatst_ok > 300:
            weg = "Home Assistant niet bereikbaar" in (self.fout or "")
            self.melding("problemen", "⚠️ Geen metingen", "Kwartiermeester krijgt al 5 minuten geen netmeting. De piekbewaking "
                         "werkt niet. " + ("Home Assistant antwoordt niet: wacht even als hij aan het herstarten is." if weg else
                         f"Sensor: {self.settings.get('entiteit_net_afname') or self.ent['entiteit_net'] or 'geen gekozen'}. "
                         "Kijk of je netmeter stroom en wifi heeft, en herlaad zijn integratie in Home Assistant."),
                         wacht_s=3600, dringend=True)
        if self.prijzen.fout and nu - (getattr(self.prijzen, "laatst_goed", 0) or self.prijzen.laatst_opgehaald) > 7200:
            self.melding("problemen", "⚠️ Geen stroomprijzen", f"{self.prijzen.fout}", wacht_s=6 * 3600)

    def _melden(self, titel, tekst):
        try:
            self.ha.dienst("persistent_notification", "create",
                           {"title": titel, "message": tekst, "notification_id": "capaciteit"})
            self._naar_gsm(titel, tekst, "waarschuwing" if "dreigt" in titel.lower() else "rapport",
                           dringend="piek" in titel.lower())
        except Exception as e:  # noqa: BLE001
            log.warning("Melding versturen mislukt: %s", e)

    # ------------------------------------------------------- kosten
    def _dag_gem_prijs(self, nu):
        dag = lokale_tijd(nu, "%Y-%m-%d")
        if self.dag_gem_cache[0] == dag and self.dag_gem_cache[1] is not None:
            return self.dag_gem_cache[1]
        start = datetime.fromtimestamp(nu).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        reeks = self.prijzen.reeks(start, start + 86400)
        gem = None
        if len(reeks) >= 80:
            gem = sum(self.allin(p) for _, p in reeks) / len(reeks)
        self.dag_gem_cache = (dag, gem)
        return gem

    def tellers_actief(self):
        return {k: self.settings.get(v) for k, v in TELLERS.items() if self.settings.get(v)}

    def _kwh(self, st):
        waarde = float(st["state"])
        eenheid = str((st.get("attributes") or {}).get("unit_of_measurement") or "")
        return waarde / 1000 if eenheid == "Wh" else waarde * 1000 if eenheid == "MWh" else waarde

    def _tellers_lezen(self):
        uit = {}
        for k, ent in self.tellers_actief().items():
            try:
                uit[k] = self._kwh(self.ha.toestand(ent))
            except Exception:  # noqa: BLE001
                pass
        return uit

    def _tellers_op(self, tijdstip):
        """Tellerstanden op een tijdstip, uit de geschiedenis van Home Assistant."""
        tellers = self.tellers_actief()
        if not tellers:
            return {}
        begin = datetime.fromtimestamp(tijdstip).astimezone().isoformat()
        einde = datetime.fromtimestamp(tijdstip + 1800).astimezone().isoformat()
        from urllib.parse import quote
        pad = (f"/api/history/period/{quote(begin)}?filter_entity_id={','.join(tellers.values())}"
               f"&end_time={quote(einde)}&no_attributes")
        reeksen = self.ha._req("GET", pad) or []
        per_ent = {}
        for reeks in reeksen:
            for st in reeks:
                try:
                    float(st["state"])
                except (KeyError, ValueError, TypeError):
                    continue
                per_ent.setdefault(st["entity_id"], st)  # eerste geldige stand = stand bij het begin
                break
        uit = {}
        for k, ent in tellers.items():
            if ent in per_ent:
                st = per_ent[ent]
                st.setdefault("attributes", {})
                try:
                    uit[k] = float(st["state"])
                except (ValueError, TypeError):
                    pass
        # eenheid zoals nu (Wh/kWh) toepassen
        for k, ent in tellers.items():
            if k in uit:
                try:
                    eenheid = str((self.ha.toestand(ent).get("attributes") or {}).get("unit_of_measurement") or "")
                    uit[k] = uit[k] / 1000 if eenheid == "Wh" else uit[k] * 1000 if eenheid == "MWh" else uit[k]
                except Exception:  # noqa: BLE001
                    pass
        return uit

    def _tellers_toepassen(self, nu, k):
        """Dagwaarden in kWh = huidige tellerstand − stand om middernacht. Kosten: per stukje aan de prijs van dat moment;
        wat er gemist werd (add-on stond stil), aan de gemiddelde prijs van de dag."""
        tellers = self.tellers_actief()
        if not tellers or nu - getattr(self, "_teller_t", 0) < 30:
            return
        self._teller_t = nu
        stand = self._tellers_lezen()
        if not stand:
            return
        start = k.setdefault("teller_start", {})
        laatst = k.setdefault("teller_laatst", {})
        middernacht = datetime.fromtimestamp(nu).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        ontbreekt = [x for x in stand if x not in start]
        if ontbreekt:
            if nu - middernacht > 300:
                try:
                    oud = self._tellers_op(middernacht)
                except Exception as e:  # noqa: BLE001
                    log.info("Tellerstand om middernacht niet gevonden: %s", e)
                    oud = {}
            else:
                oud = {}
            for x in ontbreekt:
                start[x] = oud.get(x, stand[x])
        prijs, inj, gem = self.prijs_nu(nu), self.injprijs_nu(nu), self._dag_gem_prijs(nu)
        # al (via vermogen) geteld vóór de tellers werden gebruikt: niet dubbel aanrekenen
        al_geteld = {} if k.get("bron") == "tellers" else {"afname": k.get("afname_kwh", 0.0), "injectie": k.get("injectie_kwh", 0.0)}
        for x, waarde in stand.items():
            if waarde < start[x] - 0.01:  # teller vervangen of teruggezet
                start[x] = waarde - (laatst.get(x, waarde) - start[x])
            vorig = laatst.get(x, start[x])
            delta = max(waarde - vorig, 0.0)
            gemist = x not in laatst  # eerste lezing van vandaag (na herstart of laat opgestart)
            laatst[x] = waarde
            if gemist:
                delta = max(delta - al_geteld.get(x, 0.0), 0.0)
            if x == "afname" and delta:
                p = (gem if gemist else prijs)
                if p is not None:
                    k["afname_eur"] = k.get("afname_eur", 0.0) + delta * p
            if x == "injectie" and delta and inj is not None:
                k["injectie_eur"] = k.get("injectie_eur", 0.0) + delta * inj
        dag = {x: max(stand[x] - start[x], 0.0) for x in stand}
        if "afname" in dag:
            k["afname_kwh"] = dag["afname"]
        if "injectie" in dag:
            k["injectie_kwh"] = dag["injectie"]
        if "zon" in dag:
            k["zon_kwh"] = dag["zon"]
        if "batt_laad" in dag:
            k["batt_laad_kwh"] = dag["batt_laad"]
        if "batt_ontlaad" in dag:
            k["batt_ontlaad_kwh"] = dag["batt_ontlaad"]
        if {"afname", "injectie", "zon"} <= set(dag):
            k["verbruik_kwh"] = max(dag["afname"] - dag["injectie"] + dag["zon"]
                                    - dag.get("batt_laad", 0.0) + dag.get("batt_ontlaad", 0.0), 0.0)
        k["bron"] = "tellers"

    def historiek_ophalen(self):
        """Eenmalig: dagtotalen van de afgelopen dagen uit de tellergeschiedenis van Home Assistant."""
        s = self.settings
        if not self.tellers_actief().get("afname") or s.get("historiek_gedaan"):
            return
        vandaag = datetime.now().date()
        dagen = [vandaag - timedelta(days=i) for i in range(int(s.get("historiek_dagen", 30)), 0, -1)]
        try:
            prijzen = self.prijzen.dag_gemiddelden(dagen[0], dagen[-1]) if dagen else {}
        except Exception as e:  # noqa: BLE001
            log.info("Oude prijzen niet opgehaald: %s", e)
            prijzen = {}
        grenzen = {}
        for d in dagen + [vandaag]:
            t = datetime(d.year, d.month, d.day).timestamp()
            try:
                grenzen[d] = self._tellers_op(t)
            except Exception as e:  # noqa: BLE001
                log.info("Tellers %s niet gevonden: %s", d, e)
                grenzen[d] = {}
        aangevuld = 0
        for d in dagen:
            a, b = grenzen.get(d) or {}, grenzen.get(d + timedelta(days=1)) or {}
            if "afname" not in a or "afname" not in b:
                continue
            dagtxt = d.isoformat()
            with self.lock:
                rij = self.db.kosten_dag(dagtxt) or {}
                if rij.get("bron") == "tellers":
                    continue
                nieuw = {x: max(b[x] - a[x], 0.0) for x in a if x in b}
                oud_afname = rij.get("afname_kwh") or 0.0
                rij["afname_kwh"] = nieuw["afname"]
                for x, veld in (("injectie", "injectie_kwh"), ("zon", "zon_kwh"), ("batt_laad", "batt_laad_kwh"),
                                ("batt_ontlaad", "batt_ontlaad_kwh")):
                    if x in nieuw:
                        rij[veld] = nieuw[x]
                if {"injectie", "zon"} <= set(nieuw):
                    rij["verbruik_kwh"] = max(nieuw["afname"] - nieuw["injectie"] + nieuw["zon"]
                                              - nieuw.get("batt_laad", 0.0) + nieuw.get("batt_ontlaad", 0.0), 0.0)
                epex = prijzen.get(dagtxt)
                if oud_afname > 0.5 and rij.get("afname_eur"):
                    rij["afname_eur"] = rij["afname_eur"] * nieuw["afname"] / oud_afname  # verdeling over de dag behouden
                elif epex is not None:
                    rij["afname_eur"] = nieuw["afname"] * self.allin(epex)
                if "injectie" in nieuw and epex is not None and not rij.get("injectie_eur"):
                    rij["injectie_eur"] = nieuw["injectie"] * (self.injprijs(epex) or 0.0)
                c = self.actief_contract(datetime(d.year, d.month, d.day, 12).timestamp())
                if c:
                    rij.setdefault("contract", c["naam"])
                    rij.setdefault("vaste_eur", c.get("vaste_kost", 0.0) / 365)
                rij["bron"] = "tellers (achteraf)"
                self.db.kosten_opslaan(dagtxt, {k2: v for k2, v in rij.items() if k2 != "dag"})
                aangevuld += 1
        s["historiek_gedaan"] = True
        self.settings_bestand.bewaren(s)
        self.gebeurtenis(f"Geschiedenis aangevuld uit je meters: {aangevuld} dagen")

    def _kosten_bewaren(self):
        if self.kosten:
            rond = lambda g: {k: round(v, 5) if isinstance(v, (int, float)) and not isinstance(v, bool) else v  # noqa: E731
                              for k, v in g.items() if k != "dag"}
            rij = rond(self.kosten)
            if rij.get("toestellen"):
                rij["toestellen"] = {i: rond(t) for i, t in rij["toestellen"].items()}
            self.db.kosten_opslaan(self.kosten["dag"], rij)
            self.kosten_laatst_bewaard = time.time()

    def _kosten(self, nu):
        dag = lokale_tijd(nu, "%Y-%m-%d")
        if self.kosten is None or self.kosten["dag"] != dag:
            self._kosten_bewaren()
            self.kosten = {"dag": dag, **(self.db.kosten_dag(dag) or {})}
            for k in KOSTEN_VELDEN:
                self.kosten.setdefault(k, 0.0)
            c = self.actief_contract(nu)
            if c:
                self.kosten["contract"] = c["naam"]
                self.kosten["vaste_eur"] = c.get("vaste_kost", 0.0) / 365
            self.kosten_t = nu
            return
        dt = nu - self.kosten_t
        self.kosten_t = nu
        try:
            self._tellers_toepassen(nu, self.kosten)
        except Exception as e:  # noqa: BLE001
            log.info("Tellers: %s", e)
        if dt <= 0 or dt > 60 or not self.verbonden() or self.net_w is None:
            return
        h = dt / 3600 / 1000  # W·s -> kWh
        prijs, gem = self.prijs_nu(nu), self._dag_gem_prijs(nu)
        afname, injectie = max(self.net_w, 0.0), max(-self.net_w, 0.0)
        lp = self._lp_vermogen_schatting()
        lp_net = min(lp, afname)
        batt_net = min(max(self.batt_w or 0.0, 0.0), max(afname - lp_net, 0.0)) if self.netladen_actief else 0.0
        k = self.kosten
        t = self.tellers_actief()
        if "afname" not in t:
            k["afname_kwh"] += afname * h
        if "injectie" not in t:
            k["injectie_kwh"] += injectie * h
        k["auto_kwh"] += lp * h
        k["auto_net_kwh"] += lp_net * h
        k["auto_zon_kwh"] += (lp - lp_net) * h
        k["batterij_net_kwh"] += batt_net * h
        sv = self.stroomverdeling()
        if sv:
            if "zon" not in t:
                k["zon_kwh"] += sv["zon"] * h
            if not {"afname", "injectie", "zon"} <= set(t):
                k["verbruik_kwh"] += sv["verbruik"] * h
            k["zon_eigen_kwh"] += (sv["zon_naar"]["huis"] + sv["zon_naar"]["batterij"]) * h
            k["zon_huis_kwh"] += sv["van"]["zon"] * h
            k["batt_huis_kwh"] += sv["van"]["batterij"] * h
            k["net_huis_kwh"] += sv["van"]["net"] * h
            if "batt_laad" not in t:
                k["batt_laad_kwh"] += max(self.batt_w or 0.0, 0.0) * h
            if "batt_ontlaad" not in t:
                k["batt_ontlaad_kwh"] += max(-(self.batt_w or 0.0), 0.0) * h
            if prijs is not None:
                # zon rechtstreeks naar het huis (zonder auto: die telt bij 'slim laden') en batterij naar het huis
                zon_huis = max(sv["van"]["zon"] - max(lp - lp_net, 0.0), 0.0)
                k["zon_eur"] += zon_huis * h * prijs
                k["batt_huis_eur"] += sv["van"]["batterij"] * h * prijs
            try:
                self._toestellen_tellen(nu, h, sv, prijs)
            except Exception as e:  # noqa: BLE001
                log.info("Verbruik per toestel: %s", e)
        self._temp_bijhouden(k)
        if self.gas_m3 is not None:
            if k.get("gas_start") is None or self.gas_m3 < k["gas_start"]:
                k["gas_start"] = self.gas_m3 - k.get("gas_m3", 0.0)
            k["gas_m3"] = max(self.gas_m3 - k["gas_start"], 0.0)
            k["gas_eur"] = k["gas_m3"] * self.settings.get("gas_prijs", 1.15)
        if self.sessie is not None:
            self.sessie["kwh"] += lp * h
            self.sessie["kwh_zon"] += (lp - lp_net) * h
            if prijs is not None:
                self.sessie["kost"] += lp_net * h * prijs
        if self.co2_g is not None:
            k["co2_kg"] = k.get("co2_kg", 0.0) + afname * h * self.co2_g / 1000
        inj = self.injprijs_nu(nu)
        if inj is not None:
            if "injectie" not in t:
                k["injectie_eur"] += injectie * h * inj
            if self.verkopen_actief:
                verkocht = min(max(-(self.batt_w or 0.0), 0.0), injectie)
                k["verkocht_kwh"] += verkocht * h
                k["verkocht_eur"] += verkocht * h * inj
        if prijs is not None:
            if "afname" not in t:
                k["afname_eur"] += afname * h * prijs
            # de teller kent alleen het totaal: het deel van de auto en de batterij altijd uit het vermogen
            k["auto_net_eur"] += lp_net * h * prijs
            k["batterij_net_eur"] += batt_net * h * prijs
        if gem is not None:
            k["auto_ref_eur"] += lp * h * gem
        if nu - self.kosten_laatst_bewaard >= 60:
            self._kosten_bewaren()

    def netkosten_aanvullen(self):
        """Tot en met 5.57.0 bleef de kost van auto en netladen op 0 staan zodra er een afnameteller gekoppeld was; de
        kWh werden wel geteld. Die dagen alsnog invullen: de kWh van die dag × de gemiddelde prijs van de kwartieren
        waarin geladen werd (zonder kwartierdetails: de gemiddelde netprijs van die dag). Mag telkens opnieuw lopen."""
        paren = (("auto_net_kwh", "auto_net_eur"), ("batterij_net_kwh", "batterij_net_eur"))
        aangevuld = 0
        with self.lock:
            for rij in self.db.kosten_dagen("2000-01-01"):
                mist = [(kwh, eur) for kwh, eur in paren if (rij.get(kwh) or 0) > 0.05 and not rij.get(eur)]
                if not mist:
                    continue
                begin = datetime.strptime(rij["dag"], "%Y-%m-%d")
                c = self.actief_contract(begin.timestamp() + 43200) or self.settings
                gewicht = {"auto_net_eur": [0.0, 0.0], "batterij_net_eur": [0.0, 0.0]}  # kWh, €
                for d in self.db.details(begin.timestamp(), (begin + timedelta(days=1)).timestamp()):
                    if d.get("e") is None:
                        continue
                    prijs = (d["e"] * c["prijs_vermenigvuldiger"] + c["prijs_opslag"]) * (1 + c["prijs_btw"] / 100)
                    auto = min(d.get("lp") or 0.0, d.get("a") or 0.0)
                    batt = min(d.get("bl") or 0.0, max((d.get("a") or 0.0) - auto, 0.0))
                    for eur, kwh in (("auto_net_eur", auto), ("batterij_net_eur", batt)):
                        gewicht[eur][0] += kwh
                        gewicht[eur][1] += kwh * prijs
                gedaan = False
                for kwh, eur in mist:
                    g = gewicht[eur]
                    if g[0] > 0.01:
                        prijs = g[1] / g[0]
                    elif (rij.get("afname_kwh") or 0) > 0 and rij.get("afname_eur"):
                        prijs = rij["afname_eur"] / rij["afname_kwh"]
                    else:
                        continue
                    rij[eur] = round(rij[kwh] * prijs, 5)
                    gedaan = True
                if gedaan:
                    self.db.kosten_opslaan(rij["dag"], {k: v for k, v in rij.items() if k != "dag"})
                    aangevuld += 1
        if aangevuld:
            self.gebeurtenis(f"Kost van auto en netladen alsnog berekend voor {aangevuld} " + ("dag" if aangevuld == 1 else "dagen"))
        return aangevuld

    def _optellen(self, dagen):
        som = {k: 0.0 for k in KOSTEN_VELDEN}
        for d in dagen:
            for k in KOSTEN_VELDEN:
                som[k] += d.get(k, 0.0) or 0.0
        som["auto_besparing_eur"] = som["auto_ref_eur"] - som["auto_net_eur"]
        som["batt_besparing_eur"] = som["batt_huis_eur"] - som["batterij_net_eur"] + som.get("verkocht_eur", 0.0)
        som["besparing_eur"] = som["zon_eur"] + som["batt_besparing_eur"] + max(som["auto_besparing_eur"], 0)
        som["netto_eur"] = som["afname_eur"] - som.get("injectie_eur", 0.0) + som.get("vaste_eur", 0.0)
        s = self.settings
        if s.get("vast_prijs"):
            som["vast_eur"] = som["afname_kwh"] * s["vast_prijs"] - som["injectie_kwh"] * s.get("vast_injectie", 0.0)
            som["dynamisch_winst_eur"] = som["vast_eur"] - som["netto_eur"]
        return {k: round(v, 3) for k, v in som.items()}

    def kosten_overzicht(self):
        with self.lock:
            self._kosten_bewaren()
            nu = time.time()
            begin = (datetime.fromtimestamp(nu).replace(day=1) - timedelta(days=370)).strftime("%Y-%m-%d")
            dagen = self.db.kosten_dagen(begin)
            maanden = {}
            for d in dagen:
                maanden.setdefault(d["dag"][:7], []).append(d)
            pieken = {p["maand"]: p["piek_w"] for p in self.db.maandpieken(13)}
            per_maand = [{"maand": m, "piek_w": pieken.get(m), **self._optellen(l)} for m, l in sorted(maanden.items())][-12:]
            alle_pieken = sorted(pieken.items())
            for rij in per_maand:
                vorige = [max(w, FLUVIUS_MINIMUM_W) for m, w in alle_pieken if m <= rij["maand"]][-12:]
                rij["cap_eur"] = self.cap_kost(sum(vorige) / len(vorige), rij["maand"][:4]) if vorige else None
            laatste = [{**self._optellen([d]), "dag": d["dag"]} for d in dagen[-31:]]
            alle = self.db.kosten_dagen("2000-01-01")
            jaren = {}
            for d in alle:
                jaren.setdefault(d["dag"][:4], []).append(d)
            per_jaar = [{"jaar": j, "dagen": len(l), **self._optellen(l)} for j, l in sorted(jaren.items())]
            per_contract = {}
            for d in alle:
                naam = d.get("contract") or "Voor contractbeheer"
                per_contract.setdefault(naam, []).append(d)
            contracten = [{"naam": n, "van": l[0]["dag"], "tot": l[-1]["dag"], "dagen": len(l), **self._optellen(l)}
                          for n, l in sorted(per_contract.items(), key=lambda x: x[1][0]["dag"])]
            for m in per_maand:
                m["contracten"] = sorted({d.get("contract") for d in maanden.get(m["maand"], []) if d.get("contract")})
            return {"maanden": per_maand, "dagen": laatste, "jaren": per_jaar, "contracten": contracten}

    # ------------------------------------------------------- maandrapport
    def _maandrapport(self, nu):
        s = self.settings
        d = datetime.fromtimestamp(nu)
        if not s.get("rapport_maand") or d.day != 1 or d.hour < 9:
            return
        vorige_dt = d.replace(day=1) - timedelta(days=1)
        vorige = vorige_dt.strftime("%Y-%m")
        if self.rapport_gestuurd == vorige:
            return
        self.rapport_gestuurd = vorige
        piek = next((p for p in self.db.maandpieken(13) if p["maand"] == vorige), None)
        dagen = [x for x in self.db.kosten_dagen(vorige + "-01") if x["dag"].startswith(vorige)]
        som = self._optellen(dagen)
        regels = [f"Maandpiek: {w_tekst(piek['piek_w'])} (doel {w_tekst(s['doel_w'])})" if piek else
                  "Maandpiek: geen metingen"]
        if dagen:
            regels += [
                f"Van het net: {som['afname_kwh']:.0f} kWh – € {som['afname_eur']:.2f}",
                f"Teruggeleverd: {som['injectie_kwh']:.0f} kWh",
                f"Auto: {som['auto_kwh']:.0f} kWh, waarvan {som['auto_zon_kwh']:.0f} kWh eigen stroom – "
                f"€ {som['auto_net_eur']:.2f} (besparing ± € {som['auto_besparing_eur']:.2f})",
                f"Batterij goedkoop geladen: {som['batterij_net_kwh']:.0f} kWh – € {som['batterij_net_eur']:.2f}",
            ]
        self._melden(f"📊 Maandrapport {MAANDEN[vorige_dt.month - 1]} {vorige_dt.year}", "\n".join(regels))
        self.gebeurtenis(f"Maandrapport {vorige} verstuurd")

    # ------------------------------------------------------- grootverbruikers
    def _vb_zet(self, v, t, aan, nu, reden):
        self.ha.dienst("switch", "turn_on" if aan else "turn_off", {"entity_id": v["schakelaar"]})
        t.update(aan=aan, sinds=nu, door_ons=True, reden=reden)
        self.gebeurtenis(f"{v['naam']} {'aan' if aan else 'uit'} – {reden}")
        self.melding("verbruikers", f"🔌 {v['naam']} {'aan' if aan else 'uit'}", reden[:1].upper() + reden[1:] + ".",
                     wacht_s=300, dringend="piek" in reden)

    def _verbruikers_sturen(self, nu, ber):
        s = self.settings
        lijst = [v for v in s.get("verbruikers") or [] if v.get("actief") and v.get("schakelaar")]
        if not lijst or not s["actief"] or not self.verbonden():
            return
        prijs = self.prijs_nu(nu)
        piek_dreigt = ber["prognose_w"] > self.doel_w(nu) - s["marge_w"] / 2
        batt = self.batt_w or 0.0
        net = self.net_w or 0.0
        if self.soc is not None and self.soc >= s["lp_zon_batterij_soc"]:
            overschot = -net + batt
        else:
            overschot = -net + min(batt, 0.0)
        lp_extra = max(self.lp_doel_w - self._lp_vermogen_schatting(), 0)  # laadpaal gaat voor
        overschot -= lp_extra
        ruimte = self._ruimte(ber["budget_w"]) - lp_extra
        for v in lijst:
            t = self.vb_toestand.setdefault(v["id"], {"aan": None, "sinds": 0.0, "reden": "",
                                                      "piek_tot": 0.0, "door_ons": False, "w": None})
            aan = t["aan"]
            if aan is None:
                t["reden"] = "schakelaar niet bereikbaar"
                continue
            vermogen = t["w"] if (t["w"] and aan and t["w"] > 50) else v["vermogen_w"]
            sinds = nu - t["sinds"] if t["sinds"] else 1e9
            if v["afschakelen"] and piek_dreigt and aan:
                t["herstel"] = not t["door_ons"] or v["modus"] == "piek"
                self._vb_zet(v, t, False, nu, "afgeschakeld: kwartierpiek dreigt")
                t["piek_tot"] = self.q_start + KWARTIER + 60
                overschot += vermogen
                ruimte += vermogen
                continue
            if nu < t["piek_tot"]:
                t["reden"] = "uit tot het volgende kwartier (piek)"
                continue
            if t.get("herstel") and not aan and not piek_dreigt:
                t["herstel"] = False
                t["piek_tot"] = 0.0
                self._vb_zet(v, t, True, nu, "terug aan na piek")
                t["door_ons"] = v["modus"] != "piek" and False  # was handmatig aan: niet zelf uitzetten
                ruimte -= vermogen
                continue
            if v["modus"] == "piek":
                t["reden"] = "wordt bewaakt" if aan else "uit"
                continue
            eigen = vermogen if aan else 0.0
            drempel = vermogen * (0.5 if aan else 1.0)
            wil_zon = v["modus"] in ("zon", "zon_goedkoop") and overschot + eigen >= drempel
            wil_goedkoop = (v["modus"] in ("goedkoop", "zon_goedkoop") and prijs is not None
                            and prijs <= v["prijsgrens"] and ruimte + eigen >= vermogen)
            wil_neg = bool(self.neg_nu and s.get("neg_verbruikers") and ruimte + eigen >= vermogen)
            wil_uren = bool(v["modus"] == "uren" and kwartier_start(nu) in self._goedkoopste_uren(nu, v["uren_per_dag"])
                            and ruimte + eigen >= vermogen)
            wil_zon = wil_zon or (v["modus"] == "uren" and overschot + eigen >= drempel)
            wil = wil_zon or wil_goedkoop or wil_neg or wil_uren
            if self.vakantie_aan():
                wil, wil_zon, wil_goedkoop, wil_neg, wil_uren = False, False, False, False, False
            reden = ("vakantiemodus" if self.vakantie_aan() else "zonne-overschot" if wil_zon else f"goedkoop ({prijs:.3f} €/kWh)" if wil_goedkoop
                     else "negatieve stroomprijs" if wil_neg
                     else f"een van de {v['uren_per_dag']:g} goedkoopste uren van vandaag" if wil_uren
                     else "te weinig zon" if v["modus"] == "zon" else "te duur of geen ruimte")
            if wil and not aan:
                if not t["door_ons"] or sinds >= v["min_uit_min"] * 60:
                    self._vb_zet(v, t, True, nu, reden)
                    overschot -= vermogen
                    ruimte -= vermogen
                else:
                    t["reden"] = f"{reden} – wacht (min. uit-tijd)"
            elif not wil and aan and t["door_ons"]:
                if sinds >= v["min_aan_min"] * 60:
                    self._vb_zet(v, t, False, nu, reden)
                    overschot += vermogen
                    ruimte += vermogen
                else:
                    t["reden"] = f"{reden} – blijft aan (min. aan-tijd)"
            else:
                t["reden"] = reden if (wil or not aan) else "handmatig aangezet"

    # ------------------------------------------------------- negatieve prijzen
    def _negatief_bijwerken(self, nu):
        s = self.settings
        epex = self.prijzen.epex_op(nu)
        nieuw = bool(s.get("neg_actief") and epex is not None and epex < s["neg_drempel"])
        if nieuw and not self.neg_nu:
            self.neg_sinds = nu
            # Was het maar even niet negatief, dan is er nog geen "weer normaal" gestuurd en is dit geen nieuws
            bekend = self.neg_gemeld and nu - self.neg_gemeld <= 2 * 3600
            tot = kwartier_start(nu)
            while True:
                e = self.prijzen.epex_op(tot + KWARTIER)
                if e is None or e >= s["neg_drempel"]:
                    break
                tot += KWARTIER
            self.gebeurtenis(f"Negatieve prijs ({epex * 1000:.0f} €/MWh) tot ± {lokale_tijd(tot + KWARTIER)}")
            if not bekend:
                self.melding("neg", "➖ Negatieve stroomprijs",
                             f"EPEX staat op {epex * 1000:.0f} €/MWh tot ± {lokale_tijd(tot + KWARTIER)}. "
                             "Kwartiermeester laadt de auto en batterij en zet de grootverbruikers aan.", wacht_s=3600)
        elif not nieuw and self.neg_nu:
            self.gebeurtenis("Prijs niet langer negatief")
        self.neg_nu = nieuw
        if nieuw:
            self.neg_gemeld = nu
        elif self.neg_gemeld and epex is not None:
            komend = [e for _, e in self.prijzen.reeks(nu, nu + 3600) if e is not None]
            if not s.get("neg_actief") or nu - self.neg_gemeld > 2 * 3600:
                self.neg_gemeld = 0.0  # uitgezet, of lang stilgelegen: geen nieuws meer
            elif not any(e < s["neg_drempel"] for e in komend):
                self.neg_gemeld = 0.0
                self.melding("neg", "📈 Stroomprijs weer normaal",
                             "De stroomprijs is niet langer negatief. Zet grote verbruikers die je zelf aanzette nu beter uit.",
                             wacht_s=0)
        try:
            self._omvormer_sturen(nu)
        except Exception as e:  # noqa: BLE001
            log.warning("Omvormer beperken mislukt: %s", e)
        try:
            self._omvormer_controleren(nu)
        except Exception as e:  # noqa: BLE001
            log.info("Omvormer controleren: %s", e)

    @staticmethod
    def _apc_soort(stand):
        t = (stand or "").lower()
        if "unlimited" in t or "onbeperkt" in t:
            return "vrij"
        if "zero" in t or "zonder stroom" in t:
            return "nul"
        if t in ("", "unavailable", "unknown", "none"):
            return None
        return "anders"

    def _omvormer_controleren(self, nu):
        """Kijkt met de sensor 'Actief vermogen regelmodus' na of de omvormer staat zoals Kwartiermeester
        hem zette. Huawei Solar leest die instelling maar ± elk kwartier opnieuw in, dus pas na 20 min."""
        if not self.apc_sensor or nu - self._apc_gelezen < 60:
            return
        self._apc_gelezen = nu
        self.apc_stand = self.ha.toestand(self.apc_sensor).get("state")
        soort = self._apc_soort(self.apc_stand)
        s = self.settings
        if soort is None or s.get("neg_entiteit_beperken"):
            return
        verwacht = "nul" if self.omvormer_beperkt else "vrij"
        if soort == verwacht:
            self.omvormer_pogingen = 0
            return
        if self.omvormer_gewijzigd_t is None:
            # Kwartiermeester heeft niets veranderd: alleen melden als de omvormer op nul blijft staan.
            if soort == "nul" and not self.neg_nu:
                self.melding("problemen", "☀️ Omvormer levert niets terug",
                             f"De omvormer staat op '{self.apc_stand}' en Kwartiermeester heeft dat niet gedaan. "
                             "Zet hem terug met de actie 'Maximale teruglevering' als dat niet de bedoeling is.",
                             wacht_s=12 * 3600)
            return
        if nu - self.omvormer_gewijzigd_t < 20 * 60:
            return
        if self.omvormer_pogingen < 1:
            self.omvormer_pogingen += 1
            self.gebeurtenis(f"Omvormer staat op '{self.apc_stand}' i.p.v. "
                             f"{'Zero power' if verwacht == 'nul' else 'Unlimited'} – opnieuw sturen")
            dienst = "set_zero_power_grid_connection" if verwacht == "nul" else "reset_maximum_feed_grid_power"
            if self.omvormer_device:
                self.ha.dienst("huawei_solar", dienst, {"device_id": self.omvormer_device})
            self.omvormer_gewijzigd_t = nu
            return
        tekst = (f"De omvormer staat nog op '{self.apc_stand}', ook na een tweede poging. "
                 + ("Hij levert dus nog terug aan een negatieve prijs." if verwacht == "nul" else
                    "Hij levert dus niets terug. Zet hem terug met de actie 'Maximale teruglevering' "
                    "(huawei_solar.reset_maximum_feed_grid_power) voor je omvormer."))
        self.gebeurtenis("Omvormer niet in de verwachte stand – melding verstuurd")
        self.melding("problemen", "⚠️ Omvormer niet teruggezet" if verwacht == "vrij" else "⚠️ Omvormer niet begrensd",
                     tekst, wacht_s=6 * 3600, dringend=verwacht == "vrij")

    def _omvormer_sturen(self, nu):
        """Bij negatieve prijs en nog steeds teruglevering: de omvormer niets meer laten terugleveren."""
        s = self.settings
        wil = bool(s.get("neg_omvormer_beperken") and s["actief"] and self.neg_nu)
        if wil and not self.omvormer_beperkt:
            # pas beperken als auto, batterij en verbruikers het overschot niet opslorpen
            if (self.net_w or 0) > -200:
                return
            if not hasattr(self, "_inj_sinds") or self._inj_sinds is None:
                self._inj_sinds = nu
            if nu - self._inj_sinds < 120:
                return
        if not wil:
            self._inj_sinds = None
        if wil == self.omvormer_beperkt:
            return
        ent = s.get("neg_entiteit_beperken")
        if ent:
            if wil:
                try:
                    self.omvormer_oud = self.ha.getal(ent)
                except Exception:  # noqa: BLE001
                    self.omvormer_oud = None
                self.ha.dienst("number", "set_value", {"entity_id": ent, "value": 0})
            else:
                terug = self.omvormer_oud
                if terug is None:
                    st = self.ha.toestand(ent)
                    terug = (st.get("attributes") or {}).get("max", 10000)
                self.ha.dienst("number", "set_value", {"entity_id": ent, "value": terug})
        else:
            if not self.omvormer_device:
                # De acties werken op de omvormer, niet op de batterij: neem het apparaat van de zonnepanelen-sensor.
                bron = s.get("entiteit_pv")
                dev = self.ha.template("{{ device_id('%s') }}" % bron) if bron else None
                if not dev or dev == "None":
                    raise RuntimeError("omvormer niet gevonden – kies bij Instellingen → Meters 'Zonnepanelen nu' "
                                       "(een sensor van je Huawei-omvormer)")
                self.omvormer_device = dev.strip()
            if wil:
                self.ha.dienst("huawei_solar", "set_zero_power_grid_connection", {"device_id": self.omvormer_device})
            else:
                self.ha.dienst("huawei_solar", "reset_maximum_feed_grid_power", {"device_id": self.omvormer_device})
        self.omvormer_beperkt = wil
        self.omvormer_gewijzigd_t = nu
        self.omvormer_pogingen = 0
        self.gebeurtenis("Omvormer: geen teruglevering meer (negatieve prijs)" if wil else "Omvormer: teruglevering weer normaal")

    # ------------------------------------------------------- veiligheid laadpaal
    def _veilige_stroom_zetten(self, nu):
        """Alfen e.a.: de stroom waarop de laadpaal terugvalt als hij geen opdrachten meer krijgt."""
        s = self.settings
        ent = s.get("lp_entiteit_veilige_stroom")
        if not ent or nu - getattr(self, "_veilig_t", 0) < 600:
            return
        self._veilig_t = nu
        try:
            huidig = self.ha.getal(ent)
        except Exception:  # noqa: BLE001
            huidig = None
        if huidig is None or abs(huidig - s["lp_veilige_a"]) >= 0.5:
            self.ha.dienst("number", "set_value", {"entity_id": ent, "value": s["lp_veilige_a"]})
            self.gebeurtenis(f"Veilige stroom laadpaal op {s['lp_veilige_a']} A gezet")

    def noodrem_installeren(self):
        """Automatisering in Home Assistant: valt Kwartiermeester weg, dan gaat de laadpaal naar de minimumstroom."""
        s = self.settings
        if not s.get("lp_entiteit_stroom"):
            return {"ok": False, "fout": "Koppel eerst je laadpaal (laadstroom)."}
        sensor = "sensor.kwartiermeester_prognose"
        acties = [{"action": "number.set_value", "target": {"entity_id": s["lp_entiteit_stroom"]},
                   "data": {"value": s["lp_min_a"]}}]
        for dienst in self._gsms():
            acties.append({"action": dienst, "data": {
                "title": "⚠️ Kwartiermeester reageert niet",
                "message": f"De laadpaal is uit voorzorg op {s['lp_min_a']} A gezet. Kijk de add-on na.",
                "data": {"push": {"interruption-level": "time-sensitive"}, "channel": "Kwartiermeester – dringend"}}})
        config = {
            "id": "kwartiermeester_noodrem",
            "alias": "Kwartiermeester – noodrem laadpaal",
            "description": "Gemaakt door Kwartiermeester. Krijgt Home Assistant 3 minuten geen nieuwe waarde meer van "
                           "Kwartiermeester terwijl de auto boven de minimumstroom laadt, dan gaat de laadpaal naar de "
                           "minimumstroom, zodat je kwartierpiek niet de hoogte in gaat.",
            "mode": "single",
            "triggers": [{"trigger": "template", "for": {"minutes": 1}, "value_template":
                          "{{ states('%s') in ['unavailable', 'unknown'] or states.%s is none or "
                          "(now() - states.%s.last_reported).total_seconds() > 180 }}" % (sensor, sensor, sensor)}],
            "conditions": [{"condition": "template", "value_template":
                            "{{ states('%s') | float(0) > %s }}" % (s["lp_entiteit_stroom"], s["lp_min_a"])}],
            "actions": acties,
        }
        try:
            self.ha._req("POST", "/api/config/automation/config/kwartiermeester_noodrem", config)
            self.ha._req("POST", "/api/services/automation/reload", {})
            self.gebeurtenis("Noodrem-automatisering geïnstalleerd in Home Assistant")
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "fout": str(e), "yaml": config}

    # ------------------------------------------------------- MQTT
    def mqtt_starten(self, info):
        """info = {host, port, username, password} van de Supervisor of uit de configuratie."""
        if not info or not self.settings.get("mqtt_actief", True):
            return
        self.mqtt_info = {"host": info.get("host"), "port": info.get("port", 1883)}
        self.mqtt = Mqtt(info["host"], info.get("port", 1883), info.get("username"), info.get("password"),
                         f"kwartiermeester-{os.getpid()}", f"{MQTT_BASIS}/status",
                         self._mqtt_bericht, self._mqtt_discovery)
        self.mqtt.abonneer(f"{MQTT_BASIS}/set/#")
        self.mqtt.abonneer("homeassistant/status")
        self.mqtt.start()

    def mqtt_verbonden(self):
        return bool(self.mqtt and self.mqtt.verbonden)

    def _mqtt_discovery(self):
        apparaat = {"identifiers": ["kwartiermeester"], "name": "Kwartiermeester", "manufacturer": "Kwartiermeester",
                    "model": "Slim laden & piekbeheer", "sw_version": VERSIE}
        if self.lan_ip:
            apparaat["configuration_url"] = f"http://{self.lan_ip}:{self.host_poort}"
        for soort, sleutel, naam, extra in MQTT_ENTITEITEN:
            cfg = {"name": naam, "unique_id": f"kwartiermeester_{sleutel}", "object_id": f"kwartiermeester_{sleutel}",
                   "device": apparaat, "availability_topic": f"{MQTT_BASIS}/status",
                   "state_topic": f"{MQTT_BASIS}/state", **extra}
            if soort == "select":
                cfg["value_template"] = "{{ value_json.%s_naam }}" % sleutel
            elif soort in ("switch", "binary_sensor"):
                cfg["value_template"] = "{{ 'ON' if value_json.%s else 'OFF' }}" % sleutel
            else:
                cfg["value_template"] = "{{ value_json.%s }}" % sleutel
            if soort in ("select", "switch", "number"):
                cfg["command_topic"] = f"{MQTT_BASIS}/set/{sleutel}"
            self.mqtt.publiceer(f"homeassistant/{soort}/kwartiermeester/{sleutel}/config", cfg, bewaren=True)
        self.mqtt_laatst = 0.0  # meteen de toestand sturen
        if not self._mqtt_oude_weg:
            # Sensoren van vóór MQTT (rechtstreeks via de REST-API gezet) opruimen
            self._mqtt_oude_weg = True
            for eid in ("sensor.kwartiermeester_prognose", "sensor.kwartiermeester_budget", "sensor.kwartiermeester_doel",
                        "sensor.kwartiermeester_maandpiek", "sensor.kwartiermeester_prijs", "sensor.kwartiermeester_laadpaal",
                        "sensor.kwartiermeester_batterij", "binary_sensor.kwartiermeester_negatieve_prijs",
                        "sensor.kwartiermeester_besparing_maand"):
                try:
                    st = self.ha.toestand(eid)
                    if not (st.get("attributes") or {}).get("unique_id") and "kwartiermeester" in eid:
                        self.ha._req("DELETE", "/api/states/" + eid)
                except Exception:  # noqa: BLE001
                    pass
        self.gebeurtenis("MQTT: apparaat Kwartiermeester aangemeld in Home Assistant")

    def _mqtt_bericht(self, topic, inhoud):
        if topic == "homeassistant/status":
            if inhoud.strip() == "online":
                self._mqtt_discovery()
            return
        sleutel = topic.rsplit("/", 1)[-1]
        waarde = inhoud.strip()
        if sleutel == "bat_bron":
            bron = {"automatisch": "auto", "auto": "auto", "net": "net", "batterij": "batterij"}.get(waarde.lower())
            if not bron:
                return
            nieuw = {"bat_bron": bron}
        elif sleutel == "lp_modus":
            modus = next((k for k, v in MQTT_MODI.items() if v.lower() == waarde.lower() or k == waarde.lower()), None)
            if not modus:
                return
            nieuw = {"lp_modus": modus}
        elif sleutel in ("actief", "bat_sparen", "bat_netladen", "bat_netladen_nu", "maanddoel_slim", "neg_actief", "testmodus", "vakantie", "lamp_actief"):
            nieuw = {sleutel: waarde.upper() in ("ON", "1", "TRUE")}
        elif sleutel == "doel_w":
            nieuw = {"doel_w": float(waarde)}
        else:
            return
        self.instellingen_bijwerken(nieuw)
        self.gebeurtenis(f"Via Home Assistant: {sleutel} → {waarde}")
        self.mqtt_laatst = 0.0

    def _mqtt_publiceren(self, nu):
        if not self.mqtt_verbonden() or nu - self.mqtt_laatst < 10:
            return
        self.mqtt_laatst = nu
        s = self.settings
        ber = self.berekenen(nu)
        dag = lokale_tijd(nu, "%Y-%m-%d")
        vandaag = [{k: v for k, v in self.kosten.items() if k != "dag"}] if self.kosten else []
        maand = self._optellen([d for d in self.db.kosten_dagen(lokale_tijd(nu, "%Y-%m-01")) if d["dag"] != dag] + vandaag)
        jaar = self._optellen([d for d in self.db.kosten_dagen(lokale_tijd(nu, "%Y-01-01")) if d["dag"] != dag] + vandaag)
        bat = ("netladen" if self.netladen_actief else "sparen" if self.ontlaad_geblokkeerd and "sparen" in self.ontlaad_reden
               else "tegengehouden" if self.ontlaad_geblokkeerd else "normaal")
        prijs = self.prijs_nu(nu)
        self.mqtt.publiceer(f"{MQTT_BASIS}/state", {
            "prognose": ber["prognose_w"], "budget": ber["budget_w"], "doel_nu": self.doel_w(nu),
            "maandpiek": max(self.maandpiek_w(nu), round(self.q_wh * 4)),
            "net": None if self.net_w is None else round(self.net_w),
            "prijs": None if prijs is None else round(prijs, 4),
            "injectieprijs": None if self.injprijs_nu(nu) is None else round(self.injprijs_nu(nu), 4),
            "sessie_kwh": round(self.sessie["kwh"], 2) if self.sessie else 0,
            "testmodus": bool(s.get("testmodus")),
            "laadpaal": (self.lp_reden or "–")[:250], "laadvermogen": int(self.lp_doel_w or 0),
            "batterij": bat, "besparing_maand": round(maand["besparing_eur"], 2), "besparing_jaar": round(jaar["besparing_eur"], 2),
            **self._widget_waarden(nu, ber),
            "negatieve_prijs": self.neg_nu, "piek_dreigt": ber["prognose_w"] > self.doel_w(nu),
            "lp_modus_naam": MQTT_MODI.get(s["lp_modus"], s["lp_modus"]),
            "bat_bron_naam": {"auto": "Automatisch", "net": "Net", "batterij": "Batterij"}.get(s.get("bat_bron", "auto"), "Automatisch"),
            "actief": s["actief"], "bat_sparen": s.get("bat_sparen"), "bat_netladen": s.get("bat_netladen"), "bat_netladen_nu": bool(s.get("bat_netladen_nu")),
            "maanddoel_slim": s.get("maanddoel_slim"), "neg_actief": s.get("neg_actief"), "doel_w": s["doel_w"],
            "vakantie": bool(s.get("vakantie")), "lamp_actief": bool(s.get("lamp_actief")),
            "update": (self.update_beschikbaar or {}).get("versie") or "geen",
        })

    # ------------------------------------------------------- koppeling met Home Assistant
    def _ha_koppeling(self, nu):
        s = self.settings
        # Laadmodus volgen van/naar een input_select in Home Assistant (bv. voor een Niko-knop)
        helper = s.get("ha_modus_helper")
        if helper and nu - getattr(self, "_helper_t", 0) >= 5:
            self._helper_t = nu
            try:
                st = self.ha.toestand(helper)
            except Exception:  # noqa: BLE001
                st = None
            if st and st.get("state") not in (None, "unavailable", "unknown"):
                waarde = st["state"].strip().lower()
                modus = next((m for m in LP_MODI if waarde.startswith(m)), None)
                opties = (st.get("attributes") or {}).get("options") or []
                if self.helper_laatst is not None and waarde != self.helper_laatst and modus and modus != s["lp_modus"]:
                    s["lp_modus"] = modus
                    self.settings_bestand.bewaren(s)
                    self.lp_laatst_geschreven = 0
                    self.gebeurtenis(f"Laadmodus {modus} gekozen in Home Assistant")
                elif modus != s["lp_modus"] and self.modus_gepusht != s["lp_modus"]:
                    optie = next((o for o in opties if o.strip().lower().startswith(s["lp_modus"])), None)
                    if optie:
                        self.ha.dienst("input_select", "select_option", {"entity_id": helper, "option": optie})
                        waarde = optie.strip().lower()
                    self.modus_gepusht = s["lp_modus"]
                if modus == s["lp_modus"]:
                    self.modus_gepusht = None
                self.helper_laatst = waarde
        if self.mqtt_verbonden():
            self._mqtt_publiceren(nu)
            return
        if not s.get("ha_sensoren") or nu - self.ha_laatst_gepubliceerd < 30 or not getattr(self.ha, "actief", True):
            return
        self.ha_laatst_gepubliceerd = nu
        ber = self.berekenen(nu)
        maand = self._optellen([d for d in self.db.kosten_dagen(lokale_tijd(nu, "%Y-%m-01"))] +
                               ([{k: v for k, v in self.kosten.items() if k != "dag"}] if self.kosten else []))
        bat_staat = ("netladen" if self.netladen_actief else "sparen" if self.ontlaad_geblokkeerd and "sparen" in self.ontlaad_reden
                     else "tegengehouden" if self.ontlaad_geblokkeerd else "normaal")
        sensoren = [
            ("sensor.kwartiermeester_prognose", ber["prognose_w"], {"unit_of_measurement": "W", "device_class": "power",
             "state_class": "measurement", "friendly_name": "Kwartiermeester verwacht kwartiergemiddelde", "icon": "mdi:timer-sand"}),
            ("sensor.kwartiermeester_budget", ber["budget_w"], {"unit_of_measurement": "W", "device_class": "power",
             "friendly_name": "Kwartiermeester budget rest kwartier", "icon": "mdi:gauge"}),
            ("sensor.kwartiermeester_doel", self.doel_w(nu), {"unit_of_measurement": "W", "device_class": "power",
             "friendly_name": "Kwartiermeester doel nu", "icon": "mdi:target"}),
            ("sensor.kwartiermeester_maandpiek", max(self.maandpiek_w(nu), round(self.q_wh * 4)), {"unit_of_measurement": "W",
             "device_class": "power", "friendly_name": "Kwartiermeester maandpiek", "icon": "mdi:chart-bell-curve"}),
            ("sensor.kwartiermeester_prijs", None if self.prijs_nu(nu) is None else round(self.prijs_nu(nu), 4),
             {"unit_of_measurement": "EUR/kWh", "friendly_name": "Kwartiermeester stroomprijs all-in", "icon": "mdi:currency-eur"}),
            ("sensor.kwartiermeester_laadpaal", self.lp_reden or "–", {"friendly_name": "Kwartiermeester laadpaal",
             "modus": s["lp_modus"], "vermogen_w": self.lp_doel_w, "icon": "mdi:ev-station"}),
            ("sensor.kwartiermeester_batterij", bat_staat, {"friendly_name": "Kwartiermeester batterij",
             "uitleg": self.ontlaad_reden or self.bat_uitleg(nu), "icon": "mdi:home-battery"}),
            ("binary_sensor.kwartiermeester_negatieve_prijs", "on" if self.neg_nu else "off",
             {"friendly_name": "Kwartiermeester negatieve prijs", "icon": "mdi:cash-minus"}),
            ("sensor.kwartiermeester_besparing_maand", round(maand["besparing_eur"], 2), {"unit_of_measurement": "EUR",
             "friendly_name": "Kwartiermeester besparing deze maand", "icon": "mdi:piggy-bank"}),
        ]
        for eid, waarde, attr in sensoren:
            try:
                self.ha._req("POST", "/api/states/" + eid, {"state": "unknown" if waarde is None else waarde, "attributes": attr})
            except Exception as e:  # noqa: BLE001
                log.info("Sensor %s naar HA sturen mislukt: %s", eid, e)
                break

    def _widget_waarden(self, nu, ber):
        """Korte waarden voor een widget op je gsm (via de MQTT-sensoren in Home Assistant)."""
        doel = self.doel_w(nu) or 1
        prognose = ber["prognose_w"]
        g = self.groen_info(nu) if hasattr(self, "groen_info") else None
        kw = lambda w: f"{w / 1000:.1f}".replace(".", ",")  # noqa: E731
        delen = [f"⚡ {kw(prognose)}/{kw(doel)} kW"]
        if self.soc is not None:
            delen.append(f"🔋 {self.soc:.0f} %")
        if self.auto_soc is not None and self.lp_verbonden is not False:
            delen.append(f"🚗 {self.auto_soc:.0f} %")
        p = self.prijs_nu(nu)
        if p is not None:
            delen.append(f"€ {p:.2f}".replace(".", ","))
        return {"samenvatting": " · ".join(delen)[:250], "kwartier_nu": int(round(self.q_wh * 4)),
                "piek_procent": int(round(prognose / doel * 100)),
                "batterij_soc": None if self.soc is None else round(self.soc),
                "auto_soc": None if self.auto_soc is None else round(self.auto_soc),
                "groen": None if not g or g.get("nu") is None else round(g["nu"])}

    def _goedkoopste_uren(self, nu, uren):
        """De goedkoopste kwartieren van deze kalenderdag (samen 'uren' uur)."""
        dag = lokale_tijd(nu, "%Y-%m-%d")
        sleutel = (dag, uren)
        cache = getattr(self, "_uren_cache", {})
        if sleutel in cache and nu - cache[sleutel][0] < 900:
            return cache[sleutel][1]
        begin = datetime.fromtimestamp(nu).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        reeks = [(self.allin(p), q) for q, p in self.prijzen.reeks(begin, begin + 86400) if p is not None]
        gekozen = {q for _, q in sorted(reeks)[:int(round(uren * 4))]}
        cache[sleutel] = (nu, gekozen)
        self._uren_cache = {k: v for k, v in cache.items() if k[0] == dag}
        return gekozen

    # ------------------------------------------------------- inzicht: pieken per uur van de dag
    def piekuren(self):
        with self.lock:
            rijen = self.db.kwartieren(time.time() - 60 * 86400)
            doel = self.settings["doel_w"]
        per_uur = {u: [] for u in range(24)}
        for r in rijen:
            per_uur[datetime.fromtimestamp(r["ts"]).hour].append(r["gem_w"])
        uit = []
        for u in range(24):
            w = per_uur[u]
            uit.append({"uur": u, "max_w": max(w) if w else 0, "gem_w": round(sum(w) / len(w)) if w else 0,
                        "boven_90": sum(1 for x in w if x > doel * 0.9), "dagen": len(w) // 4})
        return {"uren": uit, "doel_w": doel}

    # ------------------------------------------------------- lus
    def stap(self):
        nu = time.time()
        with self.lock:
            try:
                self.detecteren()
            except Exception as e:  # noqa: BLE001
                log.warning("Entiteiten zoeken mislukt: %s", e)
            try:
                self._meten()
            except urllib.error.URLError as e:
                self.fout = f"Home Assistant niet bereikbaar: {e}"
                log.warning(self.fout)
            except Exception as e:  # noqa: BLE001
                self.fout = f"Meting mislukt: {e}"
            droog = bool(self.settings.get("testmodus"))
            if droog and not self.ha.droog:
                # Testmodus gaat aan: eerst alles vrijgeven, anders blijft een lopende opdracht op de omvormer
                # staan terwijl Kwartiermeester niets meer stuurt.
                self.batterij_vrijgeven("testmodus aan", opnieuw_na_s=0)
                self._airco_herstellen("testmodus aan")
            elif self.ha.droog and not droog:
                # Testmodus gaat uit: in testmodus werden de vlaggen bijgewerkt zonder dat er iets gestuurd werd.
                # Eerst de omvormer in een gekende toestand zetten, dan stuurt de volgende stap alles echt.
                self.ha.droog = False
                self.batterij_vrijgeven("testmodus uit", opnieuw_na_s=0)
            self.ha.droog = droog
            if self.stoppen:  # SIGTERM: niets meer sturen, afsluiten() ruimt op
                return
            try:
                self._contract_toepassen(nu)
                self._netgebied_toepassen(nu)
            except Exception as e:  # noqa: BLE001
                log.info("Contract: %s", e)
            try:
                self._veilige_stroom_zetten(nu)
            except Exception as e:  # noqa: BLE001
                log.info("Veilige stroom: %s", e)
            self._integreren(nu)
            try:
                self._detail_bijwerken(nu)
            except Exception as e:  # noqa: BLE001
                log.info("Kwartierdetail: %s", e)
            ber = self.berekenen(nu)
            self._negatief_bijwerken(nu)
            self.plan_berekenen(nu)
            if self.stoppen:
                return
            try:
                doel, reden = self._laadpaal_beslissen(nu, ber)
                self._laadpaal_sturen(nu, doel, reden)
            except Exception as e:  # noqa: BLE001
                log.warning("Laadpaal sturen mislukt: %s", e)
                self.lp_reden = f"fout: {e}"
            try:
                self._batterij_sturen(nu, ber)
            except Exception as e:  # noqa: BLE001
                log.warning("Batterij sturen mislukt: %s", e)
            try:
                self._verbruikers_sturen(nu, ber)
            except Exception as e:  # noqa: BLE001
                log.warning("Verbruikers sturen mislukt: %s", e)
            try:
                self._nacht_controle(nu)
            except Exception as e:  # noqa: BLE001
                log.warning("Nachtcontrole airco's mislukt: %s", e)
            try:
                self._insteken_controle(nu)
            except Exception as e:  # noqa: BLE001
                log.warning("Insteekherinnering mislukt: %s", e)
            try:
                self._airco_sturen(nu, ber)
            except Exception as e:  # noqa: BLE001
                log.warning("Airco sturen mislukt: %s", e)
            try:
                self._lamp_sturen(nu, ber)
            except Exception as e:  # noqa: BLE001
                log.warning("Netlamp: %s", e)
            try:
                self._sessie_bijwerken(nu)
                self._wagen_sturen(nu)
            except Exception as e:  # noqa: BLE001
                log.info("Wagen/sessie: %s", e)
            if self.settings.get("entiteit_co2") and nu - getattr(self, "_co2_t", 0) >= 300:
                self._co2_t = nu
                self.co2_g = self._getal_of_none(self.settings["entiteit_co2"])
            self._kosten(nu)
            if not self.mqtt and nu - getattr(self, "_mqtt_gezocht", 0) >= 600:
                self._mqtt_gezocht = nu  # Mosquitto later geïnstalleerd? Dan vanzelf koppelen.
                try:
                    self.mqtt_starten(mqtt_zoeken(self.cfg))
                except Exception as e:  # noqa: BLE001
                    log.info("MQTT zoeken: %s", e)
            try:
                self._ha_koppeling(nu)
            except Exception as e:  # noqa: BLE001
                log.info("Koppeling met Home Assistant: %s", e)
            self._waarschuwen(nu, ber)
            try:
                self._taken_melden(nu)
            except Exception as e:  # noqa: BLE001
                log.warning("Taakmelding mislukt: %s", e)
            try:
                self._zon_batterij_melden(nu)
            except Exception as e:  # noqa: BLE001
                log.info("Zonmelding batterij: %s", e)
            try:
                self._dagrapport(nu)
                self._problemen(nu)
            except Exception as e:  # noqa: BLE001
                log.warning("Melding mislukt: %s", e)
            try:
                self._maandrapport(nu)
            except Exception as e:  # noqa: BLE001
                log.warning("Maandrapport mislukt: %s", e)
            for taak in (self._morgen_melden, self._zon_bijhouden, self._prijsalarm, self._weekrapport,
                         self._auto_backup, self._zelfcontrole_maand, self._netladen_leren, self._waak_controle,
                         self._zonalarm_controle):
                try:
                    taak(nu)
                except Exception as e:  # noqa: BLE001
                    log.info("%s: %s", taak.__name__, e)
            self._bewaar_state()

    def afsluiten(self):
        self.stoppen = True
        with self.lock:
            # Eerst de batterij: de Supervisor geeft maar beperkt tijd (zie timeout in config.yaml) en een
            # opdracht die blijft lopen kost geld. Daarna pas MQTT, kosten en de rest.
            try:
                self.batterij_vrijgeven("add-on gestopt", opnieuw_na_s=0)
            except Exception as e:  # noqa: BLE001
                log.warning("Batterij vrijgeven bij afsluiten mislukt: %s", e)
            self._airco_herstellen("add-on gestopt")
            self._bewaar_state()
        if self.mqtt:
            self.mqtt.sluiten()
        with self.lock:
            self._kosten_bewaren()
            if self.omvormer_beperkt:  # nooit een begrensde omvormer achterlaten
                self.neg_nu = False
                try:
                    self.settings["neg_omvormer_beperken"], oud = False, self.settings["neg_omvormer_beperken"]
                    self._omvormer_sturen(time.time())
                    self.settings["neg_omvormer_beperken"] = oud
                except Exception as e:  # noqa: BLE001
                    log.warning("Omvormer terugzetten mislukt: %s", e)
                self._bewaar_state()
            if self.lp_aan and self.settings.get("lp_entiteit_stroom") and (self.lp_ingesteld_a or 0) > self.settings["lp_min_a"]:
                try:  # niet op hoge stroom achterlaten terwijl niemand meer stuurt
                    self.ha.dienst("number", "set_value", {"entity_id": self.settings["lp_entiteit_stroom"],
                                                           "value": self.settings["lp_min_a"]}, veilig=True)
                    self.gebeurtenis(f"Laadpaal op {self.settings['lp_min_a']} A gezet (add-on stopt)")
                except Exception as e:  # noqa: BLE001
                    log.warning("Laadpaal op minimum zetten mislukt: %s", e)
            self._bewaar_state()

    # ------------------------------------------------------- instellingen
    def instellingen_bijwerken(self, nieuw):
        with self.lock:
            s = self.settings
            oud_batt_max = s["batterij_max_w"]
            oud_plan = (s["lp_plan_actief"], s["lp_plan_kwh"], s["lp_plan_vertrek"])
            oud_nacht = (s["airco_nacht"], s["airco_nacht_uur"])
            oud_insteken = (s["m_insteken"], s["insteken_uur"])
            for sleutel, waarde in nieuw.items():
                if sleutel not in DEFAULT_SETTINGS or sleutel in ("batterij_max_handmatig", "auto_zoeken_gedaan"):
                    continue
                std = DEFAULT_SETTINGS[sleutel]
                if sleutel == "notify_services":
                    s[sleutel] = [str(x) for x in (waarde if isinstance(waarde, list) else [])
                                  if re.match(r"^notify\.[\w-]+$", str(x))][:10]
                    continue
                if sleutel == "lamp_entiteiten":
                    lijst = [str(x) for x in (waarde if isinstance(waarde, list) else [])]
                    s[sleutel] = [x for x in dict.fromkeys(lijst) if re.match(r"^light\.\w+$", x)][:10]
                    continue
                if sleutel == "gsm_filters":
                    schoon = {}
                    for dienst, f in (waarde.items() if isinstance(waarde, dict) else []):
                        if re.match(r"^notify\.[\w-]+$", str(dienst)) and isinstance(f, dict):
                            schoon[dienst] = {"uit": [str(x) for x in f.get("uit") or [] if re.match(r"^\w+$", str(x))][:20],
                                              "wagens": [str(x) for x in f.get("wagens") or []][:10]}
                    s[sleutel] = schoon
                    continue
                if sleutel == "vergelijk_contracten":
                    lijst = []
                    for c in (waarde if isinstance(waarde, list) else [])[:6]:
                        if not isinstance(c, dict):
                            continue
                        rij = {"naam": str(c.get("naam") or "Ander contract")[:60]}
                        for k, (lo, hi) in (("prijs_dag", (0, 3)), ("prijs_nacht", (0, 3)), ("injectie", (-1, 2)),
                                            ("vaste_kost", (0, 1000))):
                            try:
                                v = float(c.get(k)) if c.get(k) not in (None, "") else None
                            except (TypeError, ValueError):
                                v = None
                            rij[k] = None if v is None or not math.isfinite(v) else min(max(v, lo), hi)
                        if rij["prijs_dag"]:
                            lijst.append(rij)
                    s[sleutel] = lijst
                    continue
                if sleutel == "voorschotten":
                    s[sleutel] = jaarkost.voorschotten_normaliseren(waarde)
                    continue
                if sleutel == "netgebied":
                    if waarde == "" or waarde in tarieven.NETGEBIEDEN:
                        s[sleutel] = waarde
                    continue
                if sleutel == "laad_gewest":
                    if str(waarde) in ("vlaanderen", "brussel", "wallonie"):
                        s[sleutel] = str(waarde)
                    continue
                if sleutel == "tabs_verbergen":
                    lijst = waarde if isinstance(waarde, list) else []
                    s[sleutel] = [t for t in dict.fromkeys(str(x) for x in lijst) if t in TABS_VERBERGBAAR]
                    continue
                if sleutel == "m_stil_modus":
                    if waarde in ("stil", "geen"):
                        s[sleutel] = waarde
                    continue
                if isinstance(std, list):
                    s[sleutel] = (self._meetpunten_normaliseren(waarde) if sleutel == "meetpunten"
                                  else self._leveranciers_normaliseren(waarde) if sleutel == "leveranciers"
                                  else self._contracten_normaliseren(waarde) if sleutel == "contracten"
                                  else self._voertuigen_normaliseren(waarde) if sleutel == "voertuigen"
                                  else self._taken_normaliseren(waarde) if sleutel == "taken"
                                  else self._verbruikers_normaliseren(waarde))
                    continue
                if sleutel == "prijs_bron":
                    if str(waarde) in ("epex", "ha"):
                        s[sleutel] = str(waarde)
                        self.prijzen.laatst_opgehaald = 0.0  # meteen opnieuw ophalen
                    continue
                if sleutel == "prijs_entiteit":
                    self.prijzen.laatst_opgehaald = 0.0
                if sleutel == "bat_bron":
                    if str(waarde) in ("auto", "net", "batterij"):
                        s[sleutel] = str(waarde)
                    continue
                if sleutel == "bat_prijsgrens_modus":
                    if str(waarde) in ("vraag", "negeren", "streng"):
                        s[sleutel] = str(waarde)
                        self._bat_cache = None
                    continue
                if sleutel == "bat_prijsgrens_toestaan_van":
                    try:
                        t = float(waarde or 0)
                    except (TypeError, ValueError):
                        continue
                    if t == 0 or abs(t - time.time()) <= 48 * 3600:
                        s[sleutel] = t
                        self._bat_cache = None
                    continue
                if sleutel == "bat_prijsgrens_toestaan_tot":
                    try:
                        t = float(waarde or 0)
                    except (TypeError, ValueError):
                        continue
                    if t == 0 or time.time() < t <= time.time() + 48 * 3600:
                        s[sleutel] = t
                        self._bat_cache = None
                        if t:
                            van = s.get("bat_prijsgrens_toestaan_van") or 0
                            self.gebeurtenis("Batterij: laden boven de maximumprijs eenmalig toegestaan"
                                             + (f" van {lokale_tijd(van)}" if van else "") + f" tot {lokale_tijd(t)}")
                        else:
                            s["bat_prijsgrens_toestaan_van"] = 0
                    continue
                if sleutel == "netsoort":
                    if str(waarde) in ("230", "400"):
                        s[sleutel] = str(waarde)
                    continue
                if sleutel == "lp_entiteit_fasen":
                    self.fasen_gelezen = False
                if isinstance(std, bool):
                    s[sleutel] = bool(waarde)
                elif isinstance(std, str):
                    w = str(waarde or "").strip()
                    if sleutel == "lp_modus" and w not in LP_MODI:
                        continue
                    if sleutel in ("lp_plan_vertrek", "m_stil_van", "m_stil_tot") and not re.match(r"^\d{1,2}:\d{2}$", w):
                        continue
                    if sleutel in ("airco_nacht_uur", "insteken_uur") and not nacht.uur_geldig(w):
                        continue
                    if sleutel == "toegang_pin" and w and not re.match(r"^\d{4,8}$", w):
                        continue
                    if sleutel in ("vakantie_tot", "afrekening_start") and w and not re.match(r"^\d{4}-\d{2}-\d{2}$", w):
                        continue
                    s[sleutel] = w
                else:
                    if sleutel not in GRENZEN:
                        log.warning("Instelling %s heeft geen grenzen – genegeerd", sleutel)
                        continue
                    lo, hi = GRENZEN[sleutel]
                    v = float(waarde)
                    if not math.isfinite(v):  # nan/inf (bv. via MQTT) nooit in de instellingen
                        continue
                    v = min(max(v, lo), hi)
                    s[sleutel] = int(v) if isinstance(std, int) else round(v, 4)
            ids = [v["id"] for v in s.get("voertuigen") or []]
            if s.get("actief_voertuig") not in ids:
                s["actief_voertuig"] = ids[0] if ids else ""
            if s["lp_min_a"] > s["lp_max_a"]:
                s["lp_min_a"] = s["lp_max_a"]
            if s["lamp_geel_w"] > s["lamp_rood_w"]:
                s["lamp_geel_w"] = s["lamp_rood_w"]
            self._lamp_wacht_tot = 0.0  # meteen toepassen
            self.lamp_strijd, self._lamp_herstel_n = False, 0
            if s["batterij_max_w"] != oud_batt_max:
                s["batterij_max_handmatig"] = True
            nieuw_plan = (s["lp_plan_actief"], s["lp_plan_kwh"], s["lp_plan_vertrek"])
            if nieuw_plan != oud_plan and s["lp_plan_actief"]:
                self.plan_geladen_wh = 0.0
                self.gebeurtenis(f"Laadplan: {s['lp_plan_kwh']:.0f} kWh tegen {s['lp_plan_vertrek']}")
            if (s["airco_nacht"], s["airco_nacht_uur"]) != oud_nacht:
                self._nacht_overslaan(time.time())
            if (s["m_insteken"], s["insteken_uur"]) != oud_insteken:
                self._insteken_overslaan(time.time())
            self._kabel_cache = None
            self.settings_bestand.bewaren(s)
            self._bat_cache = self._voorsp_cache = None
            self._samen_reset()
            self.lp_laatst_geschreven = 0  # meteen toepassen
            self._wagens_cache = None
            if "entiteit_buitentemp" in nieuw:  # meteen de weervoorspelling ophalen, niet pas over een half uur
                self.temp_voorspelling = {}
                threading.Thread(target=self._temp_voorspelling_ophalen, args=(time.time(), True), daemon=True).start()
            if nieuw.get("entiteit_buitentemp") or nieuw.get("entiteit_gas"):
                s["gas_historiek_gedaan"] = False
                threading.Thread(target=self.gas_historiek, daemon=True).start()
            if "teller_afname" in nieuw and nieuw.get("teller_afname"):
                threading.Thread(target=self.historiek_ophalen, daemon=True).start()
            self.contract_id = None
            self._contract_toepassen(time.time(), melden=False)
            self._netgebied_toepassen(time.time())
            c = self.actief_contract()
            if c and self.kosten:  # vandaag telt mee voor het contract zoals het nu is ingesteld
                self.kosten["contract"] = c["naam"]
                self.kosten["vaste_eur"] = c.get("vaste_kost", 0.0) / 365
            return {k: v for k, v in s.items() if k != "toegang_pin"}

    @staticmethod
    def _taken_normaliseren(lijst):
        uit = []
        for i, v in enumerate(lijst if isinstance(lijst, list) else []):
            if not isinstance(v, dict):
                continue
            n = dict(TAAK_STANDAARD)
            n["id"] = str(v.get("id") or f"taak{int(time.time() * 1000)}{i}")
            n["naam"] = str(v.get("naam") or n["naam"])[:30]
            n["actief"] = bool(v.get("actief", True))
            n["melden"] = bool(v.get("melden", True))
            n["vermogen_sensor"] = str(v.get("vermogen_sensor") or "")
            for k in ("niet_voor", "klaar_tegen"):
                w = str(v.get(k) or n[k])
                n[k] = w if re.match(r"^\d{2}:\d{2}$", w) else n[k]
            for k, lo, hi in (("duur_min", 15, 720), ("vermogen_w", 50, 10000)):
                try:
                    n[k] = int(min(max(float(v.get(k, n[k])), lo), hi))
                except (TypeError, ValueError):
                    pass
            uit.append(n)
        return uit[:8]

    @staticmethod
    def _getal_tussen(w, lo, hi, std):
        try:
            v = float(w)
        except (TypeError, ValueError):
            return std
        return std if not math.isfinite(v) else round(min(max(v, lo), hi), 1)

    @staticmethod
    def _meetpunten_normaliseren(lijst):
        uit = []
        for i, v in enumerate(lijst if isinstance(lijst, list) else []):
            if not isinstance(v, dict):
                continue
            try:
                schatting = int(min(max(float(v.get("schatting_w") or 0), 0), 15000))
            except (TypeError, ValueError):
                schatting = 0
            aan = str(v.get("aan_entiteit") or "")
            uit.append({"id": str(v.get("id") or f"meet{int(time.time() * 1000)}{i}"),
                        "naam": str(v.get("naam") or "Stopcontact")[:30], "sensor": str(v.get("sensor") or ""),
                        # zonder meter: aan/uit-entiteit (climate, switch…) + geschat vermogen als hij aan staat
                        "aan_entiteit": aan if re.match(r"^(climate|switch|input_boolean|binary_sensor|fan)\.[\w-]+$", aan) else "",
                        "schatting_w": schatting,
                        # alleen voor airco's (climate): slim sturen
                        "slim": bool(v.get("slim", False)),
                        "nacht_uit": bool(v.get("nacht_uit", True)),
                        "piek_graden": Regelaar._getal_tussen(v.get("piek_graden"), 0, 5, 2),
                        "zon_graden": Regelaar._getal_tussen(v.get("zon_graden"), 0, 3, 1)})
        return uit[:12]

    @staticmethod
    def _contracten_normaliseren(lijst):
        uit = []
        for i, v in enumerate(lijst if isinstance(lijst, list) else []):
            if not isinstance(v, dict):
                continue
            n = dict(CONTRACT_STANDAARD)
            n["id"] = str(v.get("id") or f"contract{int(time.time() * 1000)}{i}")
            n["naam"] = str(v.get("naam") or n["naam"])[:50]
            n["leverancier"] = str(v.get("leverancier") or "")[:40]
            for k in ("start", "einde"):
                d = str(v.get(k) or "")
                n[k] = d if re.match(r"^\d{4}-\d{2}-\d{2}$", d) else ""
            n["inj_actief"] = bool(v.get("inj_actief"))
            for k, (lo, hi) in CONTRACT_GETALLEN.items():
                try:
                    n[k] = round(min(max(float(v.get(k, n[k])), lo), hi), 5)
                except (TypeError, ValueError):
                    pass
            uit.append(n)
        uit.sort(key=lambda c: c["start"] or "0000")
        return uit[:20]

    @staticmethod
    def _voertuigen_normaliseren(lijst):
        uit = []
        for i, v in enumerate(lijst if isinstance(lijst, list) else []):
            if not isinstance(v, dict):
                continue
            n = dict(AUTO_STANDAARD)
            n["id"] = str(v.get("id") or f"auto{int(time.time() * 1000)}{i}")
            n["naam"] = str(v.get("naam") or n["naam"])[:40]
            n["soc_entiteit"] = str(v.get("soc_entiteit") or "")
            n["verbonden_entiteit"] = str(v.get("verbonden_entiteit") or "")
            n["bereik_entiteit"] = str(v.get("bereik_entiteit") or "")
            for k in ("km_entiteit", "laaddoel_entiteit", "klimaat_entiteit"):
                n[k] = str(v.get(k) or "")
            try:
                n["voorverwarmen_min"] = int(min(max(float(v.get("voorverwarmen_min") or 0), 0), 60))
            except (TypeError, ValueError):
                n["voorverwarmen_min"] = 0
            try:
                g = v.get("verbruik_gemeten")
                n["verbruik_gemeten"] = None if g in (None, "") else round(min(max(float(g), 8), 40), 1)
            except (TypeError, ValueError):
                n["verbruik_gemeten"] = None
            for k, lo, hi in (("capaciteit_kwh", 5, 200), ("min_soc", 0, 100), ("max_soc", 10, 100),
                              ("verbruik_kwh_100km", 8, 40)):
                try:
                    n[k] = min(max(float(v.get(k, n[k])), lo), hi)
                except (TypeError, ValueError):
                    pass
            schema = {}
            for dag, regel in (v.get("vertrek") or {}).items():
                if str(dag) not in "0123456" or len(str(dag)) != 1 or not isinstance(regel, dict):
                    continue
                tijd = str(regel.get("tijd") or "07:30")
                try:
                    soc = int(min(max(float(regel.get("soc", 80)), 10), 100))
                except (TypeError, ValueError):
                    soc = 80
                schema[str(dag)] = {"aan": bool(regel.get("aan")), "tijd": tijd if re.match(r"^\d{2}:\d{2}$", tijd) else "07:30",
                                    "soc": soc}
            n["vertrek"] = schema
            uit.append(n)
        return uit[:6]

    @staticmethod
    def _verbruikers_normaliseren(lijst):
        uit = []
        for i, v in enumerate(lijst if isinstance(lijst, list) else []):
            if not isinstance(v, dict):
                continue
            n = dict(VB_STANDAARD)
            n["id"] = str(v.get("id") or f"vb{int(time.time() * 1000)}{i}")
            n["naam"] = str(v.get("naam") or n["naam"])[:40]
            n["schakelaar"] = str(v.get("schakelaar") or "")
            n["vermogen_sensor"] = str(v.get("vermogen_sensor") or "")
            n["modus"] = v.get("modus") if v.get("modus") in VB_MODI else "zon"
            n["afschakelen"] = bool(v.get("afschakelen", True))
            n["actief"] = bool(v.get("actief", True))
            for k, lo, hi in (("vermogen_w", 10, 15000), ("prijsgrens", -1, 2), ("uren_per_dag", 0, 24),
                              ("min_aan_min", 0, 240), ("min_uit_min", 0, 240)):
                try:
                    n[k] = min(max(float(v.get(k, n[k])), lo), hi)
                except (TypeError, ValueError):
                    pass
            n["vermogen_w"] = int(n["vermogen_w"])
            uit.append(n)
        return uit[:10]

    # ------------------------------------------------------- status
    def controle(self):
        e, s = self.ent, self.settings
        lp_ok = self.lp_gekoppeld()
        return [
            *([{"naam": "Verbinding met Home Assistant", "ok": self.ha_bereikbaar,
                "info": "verbonden" if self.ha_bereikbaar else (self.fout or "nog geen verbinding")}]
              if getattr(self.ha, "actief", True) else []),
            *([{"naam": "Huawei rechtstreeks (Modbus TCP)", "ok": self.ha.lokaal.fout is None and bool(self.ha.lokaal.waarden),
                "info": (self.ha.lokaal.fout or f"verbonden met {self.ha.lokaal.host}"
                         + (" · ingelogd" if self.ha.lokaal.ingelogd else " · inloggen mislukt" if self.ha.lokaal.ingelogd is False else ""))}]
              if getattr(self.ha, "lokaal", None) else []),
            *([{"naam": "Doorgeefluik voor Huawei Solar (Home Assistant)",
                "ok": self.ha.lokaal.proxy.fout is None,
                "info": self.ha.lokaal.proxy.fout or (
                    f"zet in de Huawei Solar-integratie host {self.ha.lokaal.proxy_host or 'het adres van Kwartiermeester'}, "
                    f"poort {self.ha.lokaal.proxy.poort}"
                    + (f" · {len(self.ha.lokaal.proxy.klanten)} verbonden" if self.ha.lokaal.proxy.klanten else " · nog niemand verbonden"))}]
              if getattr(getattr(self.ha, "lokaal", None), "proxy", None) else []),
            {"naam": "Netmeter", "ok": self.net_w is not None and self.net_bron != "reserve",
             "info": self.net_sensoren() or "niet gevonden – kies de sensoren bij Instellingen → Meters"},
            {"naam": "Batterij", "ok": bool(e["entiteit_batterij"]) and self.batt_w is not None,
             "info": e["entiteit_batterij"] or "niet gevonden"},
            {"naam": "Batterij bijsturen", "ok": bool(self.schrijven_ok and e["entiteit_batterij_max_ontladen"]),
             "info": (f"{e['entiteit_batterij_max_laden']} · {e['entiteit_batterij_max_ontladen']}"
                      if self.schrijven_ok and e["entiteit_batterij_max_ontladen"] else
                      "geen number-entiteit voor max. laad-/ontlaadvermogen gevonden – zet 'verhoogde rechten' "
                      "aan in Huawei Solar, herlaad de integratie en maak de velden in de add-on-configuratie leeg")},
            {"naam": "Batterij goedkoop netladen", "ok": bool(self.batterij_device),
             "info": "klaar" if self.batterij_device else "apparaat van de batterij niet gevonden"},
            {"naam": "Prijzen", "ok": self.prijzen.epex_op(time.time()) is not None,
             "info": self.prijzen.fout or (f"nu € {self.prijs_nu():.3f}/kWh · bron: {getattr(self.prijzen, 'bron', '?')}".replace(".", ",", 1)
                                           if self.prijs_nu() is not None else "nog niet opgehaald")},
            *([{"naam": "Laadmodus-keuzelijst", "ok": True, "info": s["ha_modus_helper"]}]
              if s.get("ha_modus_helper") and self.helper_laatst is not None else []),
            {"naam": "Laadpaal gekoppeld", "ok": lp_ok,
             "info": s["lp_entiteit_stroom"] if lp_ok else "kies hieronder de entiteiten van je laadpaal",
             "laadpaal": True},
            self.waak_controle_regel(time.time()),
        ]

    def status(self):
        with self.lock:
            nu = time.time()
            ber = self.berekenen(nu)
            plan = self.plan_berekenen(nu)
            pieken = self.db.maandpieken(13)
            maand_nu = lokale_tijd(nu, "%Y-%m")
            maandpiek = next((p for p in pieken if p["maand"] == maand_nu), None)
            lopend = round(self.q_wh * 4)
            if ber["kwartier_gem_tot_nu_w"] and (not maandpiek or lopend > maandpiek["piek_w"]):
                maandpiek = {"maand": maand_nu, "piek_w": lopend, "ts": self.q_start, "lopend": True}
            laatste = [p for p in pieken if p["maand"] != maand_nu][-11:]
            reeks = [max(p["piek_w"], FLUVIUS_MINIMUM_W) for p in laatste]
            if maandpiek:
                reeks.append(max(maandpiek["piek_w"], FLUVIUS_MINIMUM_W))
            return {
                "versie": VERSIE, "tijd": nu, "verbonden": self.verbonden(), "fout": self.fout,
                "delen_beschikbaar": bool(getattr(getattr(self, "delen", None), "beschikbaar", False)),
                "instellingen": {k: v for k, v in self.settings.items() if k != "toegang_pin"},
                "net_w": None if self.net_w is None else round(self.net_w),
                "net_sensoren": self.net_sensoren(), "net_bron": self.net_bron,
                "afname_w": None if self.net_w is None else round(max(self.net_w, 0)),
                "batterij_w": None if self.batt_w is None else round(self.batt_w),
                "batterij_soc": self.soc,
                "batterij_limiet_w": self.batt_limiet_huidig,
                "batterij_toegestaan_w": self._batterij_toegestaan_laden(ber),
                "ontlaad_geblokkeerd": self.ontlaad_geblokkeerd,
                "netladen_actief": self.netladen_actief,
                "netladen_vermogen": self.netladen_vermogen,
                "netladen_max_w": self.netladen_max_w,
                "kwartier_start": self.q_start, **ber,
                "doel_nu_w": self.doel_w(nu), "maandpiek_vast_w": self.maandpiek_w(nu),
                "ontlaad_reden": self.ontlaad_reden,
                "sparen": self.spaar_plan(nu),
                "logo": {"url": self.logo_url, "info": self.logo_info},
                "testmodus": bool(self.settings.get("testmodus")),
                "co2_g": self.co2_g,
                "sessie": ({k: v for k, v in self.sessie.items() if k != "laatst_laden"} if self.sessie else None),
                "net_reserve_w": None if self.net_reserve_w is None else round(self.net_reserve_w),
                "mqtt": {"verbonden": self.mqtt_verbonden(), "fout": self.mqtt.fout if self.mqtt else None,
                         "broker": self.mqtt_info},
                "negatief": {"nu": self.neg_nu, "omvormer_beperkt": self.omvormer_beperkt,
                             "apc_sensor": self.apc_sensor, "apc_stand": self.apc_stand,
                             "epex": self.prijzen.epex_op(nu)},
                "prijs_nu": self.prijs_nu(nu),
                "prijs_bron": getattr(self.prijzen, "bron", None),
                "zoek_rapport": self.zoek_rapport,
                "taken_planning": self.taak_planning(nu),
                "stroom": self.stroomverdeling(),
                "gas_meter": self.gas_m3,
                "prijzen_morgen": self.prijzen_morgen(nu),
                "prijzen_tot": (max(self.prijzen.epex) + KWARTIER) if self.prijzen.epex else None,
                "bat_vensters": self.bat_vensters(nu),
                "bat_uitleg": self.bat_uitleg(nu),
                "bat_voorstel": self.bat_voorstel,
                "bat_kalibratie": self.bat_kalibratie,
                "buiten": self._buiten_info(nu),
                "bat_toegestaan_tot": (self.settings.get("bat_prijsgrens_toestaan_tot") or 0)
                if (self.settings.get("bat_prijsgrens_toestaan_tot") or 0) > nu else None,
                "bat_toegestaan_van": self.settings.get("bat_prijsgrens_toestaan_van") or None,
                "laadpaal": {
                    "gekoppeld": self.lp_gekoppeld(), "vermogen_w": None if self.lp_w is None else round(self.lp_w),
                    "verbonden": self.lp_verbonden, "aan": self.lp_aan, "stroom_a": self.lp_ingesteld_a,
                    "status": getattr(self, "lp_status_tekst", None),
                    "fout": getattr(self, "lp_w_fout", None) or getattr(self, "lp_verbonden_fout", None),
                    "doel_w": self.lp_doel_w, "reden": self.lp_reden, "netladen": self.lp_netladen,
                    "min_w": self.lp_min_w(), "max_w": self.lp_max_w(),
                },
                "plan": plan,
                "volgende_vertrek": {w["id"]: volgende_vertrek_wagen(nu, w) for w in self.settings.get("voertuigen") or []},
                "auto_soc": self.auto_soc,
                "voertuig": self.voertuig(),
                "wagens_info": self.wagens_info(nu),
                "voertuig_automatisch": bool(self.auto_automatisch),
                "fasen": {"wissel": self.fase_wissel_mogelijk(), "actief": self.fasen_actief if self.fase_wissel_mogelijk()
                          else int(self.settings["lp_fasen"])},
                "zon": {"vandaag_rest": self.zon_vandaag_rest, "morgen": self.zon_morgen,
                        "bat_doel_effectief": self.bat_doel_effectief(nu)[0],
                        "bat_laad_tot": self.bat_laad_tot(nu),
                        "bat_laad_kwh": (self.bat_laad_plan or {}).get("kwh")},
                "verbruikers": [{**v, **{k: self.vb_toestand.get(v["id"], {}).get(k) for k in ("aan", "reden", "w")}}
                                for v in self.settings.get("verbruikers") or []],
                "kosten_vandaag": ({k: (round(v, 3) if isinstance(v, (int, float)) else v) for k, v in self.kosten.items() if k not in ("dag", "toestellen")}
                                   if self.kosten else None),
                "maandpiek": maandpiek,
                "gemiddelde_12m_w": round(sum(reeks) / len(reeks)) if reeks else None,
                "cap_kost_maand": None if not reeks else self.cap_kost(sum(reeks) / len(reeks)),
                "piek_uitleg": self.piek_status(maandpiek),
                "cap_kost_doel": self.cap_kost(self.settings["doel_w"]),
                "injprijs_nu": self.injprijs_nu(nu),
                "contract": self.actief_contract(nu),
                "nettarief": self.nettarief_voorstel(),
                "aircos": self.aircos_status(),
                "airco_nacht": self.nacht_status(),
                "insteken": self.insteken_status(nu),
                "lamp": self.lamp_status(nu),
                "meetpunten": [{**m, "w": None if m["id"] not in self.meet_w else round(self.meet_w[m["id"]]),
                                "geschat": m["id"] in getattr(self, "meet_geschat", set())}
                               for m in self.settings.get("meetpunten") or []],
                "verkopen_actief": self.verkopen_actief,
                "maanden_gemeten": len(reeks),
                "controle": self.controle(),
                "waak": self.waak_status(nu),
                "zon_alarm": self.zonalarm_status(),
                "meld_opties": self.meld_opties,
                "addon": ADDON, "poort": self.host_poort, "lan_ip": self.lan_ip, "addon_slug": self.addon_slug,
                "pin_ingesteld": bool(self.settings.get("toegang_pin")),
                "gebeurtenissen": list(self.gebeurtenissen),
            }

    def export_csv(self, soort):
        """CSV voor Excel (Belgische instellingen: ; als scheiding, komma als decimaalteken)."""
        def getal(v, d=3):
            return "" if v is None else f"{v:.{d}f}".replace(".", ",")
        with self.lock:
            self._kosten_bewaren()
            if soort == "sessies":
                regels = ["wagen;begin;einde;geladen (kWh);waarvan zon (kWh);kost net (€);batterij begin (%);batterij einde (%)"]
                for x in self.db.sessies(0):
                    regels.append(";".join([x.get("wagen", ""), lokale_tijd(x["start"], "%Y-%m-%d %H:%M"),
                                            lokale_tijd(x["einde"], "%Y-%m-%d %H:%M"), getal(x.get("kwh")), getal(x.get("kwh_zon")),
                                            getal(x.get("kost"), 2), getal(x.get("soc_start"), 0), getal(x.get("soc_einde"), 0)]))
                return "\ufeff" + "\r\n".join(regels) + "\r\n"
            if soort == "kwartieren":
                regels = ["datum;begin;gemiddeld vermogen van het net (W)"]
                for r in self.db.kwartieren(time.time() - 400 * 86400):
                    regels.append(f"{lokale_tijd(r['ts'], '%Y-%m-%d')};{lokale_tijd(r['ts'])};{getal(r['gem_w'], 0)}")
            else:
                velden = [("afname_kwh", "van het net (kWh)"), ("afname_eur", "kost net (€)"), ("injectie_kwh", "teruggeleverd (kWh)"),
                          ("verbruik_kwh", "verbruik (kWh)"), ("zon_kwh", "zon opgewekt (kWh)"), ("zon_eigen_kwh", "zon zelf gebruikt (kWh)"),
                          ("auto_kwh", "auto geladen (kWh)"), ("auto_net_eur", "auto kost (€)"), ("batterij_net_kwh", "batterij van net (kWh)"),
                          ("batterij_net_eur", "batterij netladen kost (€)"), ("gas_m3", "gas (m³)"), ("gas_eur", "gas kost (€)"),
                          ("zon_eur", "besparing zon (€)"), ("batt_besparing_eur", "besparing batterij (€)"),
                          ("auto_besparing_eur", "besparing slim laden (€)"), ("besparing_eur", "besparing totaal (€)"),
                          ("injectie_eur", "opbrengst teruglevering (€)"), ("netto_eur", "netto kost stroom (€)"),
                          ("verkocht_kwh", "batterij verkocht (kWh)"), ("verkocht_eur", "batterij verkocht (€)")]
                pieken = {}
                for r in self.db.kwartieren(time.time() - 400 * 86400):
                    dag = lokale_tijd(r["ts"], "%Y-%m-%d")
                    pieken[dag] = max(pieken.get(dag, 0), r["gem_w"])
                regels = ["datum;" + ";".join(t for _, t in velden) + ";hoogste kwartier (W)"]
                for d in self.db.kosten_dagen("2000-01-01"):
                    som = self._optellen([d])
                    regels.append(d["dag"] + ";" + ";".join(getal(som.get(k)) for k, _ in velden) + ";" + getal(pieken.get(d["dag"]), 0))
            return "\ufeff" + "\r\n".join(regels) + "\r\n"

    def backup(self):
        with self.lock:
            self._kosten_bewaren()
            return {"programma": "Kwartiermeester", "versie": VERSIE, "datum": lokale_tijd(time.time(), "%Y-%m-%d %H:%M"),
                    "instellingen": {k: v for k, v in self.settings.items() if k != "toegang_pin"},
                    "geschiedenis": self.db.alles(), "facturen": self.facturen()}

    def herstellen(self, data):
        inst = data.get("instellingen") if isinstance(data, dict) else None
        if not isinstance(inst, dict) or data.get("programma") != "Kwartiermeester":
            raise ValueError("Dit is geen back-up van Kwartiermeester")
        uit = self.instellingen_bijwerken(inst)
        if isinstance(data.get("geschiedenis"), dict):
            with self.lock:
                self.db.alles_terugzetten(data["geschiedenis"])
                self.kosten = None  # opnieuw inlezen
                self._maandpiek_cache = (0.0, None, 0)
                self.netkosten_aanvullen()
        self.facturen_terugzetten(data.get("facturen"))
        self.gebeurtenis(f"Instellingen teruggezet uit back-up van {data.get('datum', '?')}")
        return uit

    def prijsreeks(self):
        with self.lock:
            nu = time.time()
            van = kwartier_start(nu) - 4 * 3600
            plan = set(self.plan_kwartieren)
            bat = self.bat_laad_kwartieren(nu)
            auto = set(self.auto_verwacht(nu)) if self.samen_aan() else plan
            dure = set(self.spaar_plan(nu)["dure"]) if self.settings.get("bat_sparen") else set()
            neg = self.settings["neg_drempel"]
            return [{"ts": q, "prijs": round(self.allin(p), 4), "plan": q in plan, "bat": q in bat, "auto": q in auto,
                     "dure": q in dure, "neg": bool(self.settings.get("neg_actief") and p < neg)}
                    for q, p in self.prijzen.reeks(van, van + 48 * 3600)]

    def entiteiten(self):
        with self.lock:
            return self.entiteit_opties


# ---------------------------------------------------------------------------
#  MQTT (zonder extra pakketten): Kwartiermeester als apparaat in Home Assistant
# ---------------------------------------------------------------------------
class Mqtt:
    """Minimale MQTT 3.1.1-client (QoS 0) met automatisch herverbinden."""

    def __init__(self, host, poort, gebruiker, wachtwoord, client_id, will_topic, bij_bericht, bij_verbinden):
        self.host, self.poort = host, int(poort)
        self.gebruiker, self.wachtwoord = gebruiker or "", wachtwoord or ""
        self.client_id, self.will_topic = client_id, will_topic
        self.bij_bericht, self.bij_verbinden = bij_bericht, bij_verbinden
        self.sock = None
        self.verbonden = False
        self.fout = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.abonnementen = []
        self._pid = 0

    # --- codering
    @staticmethod
    def _tekst(t):
        b = t.encode("utf-8")
        return len(b).to_bytes(2, "big") + b

    @staticmethod
    def _pakket(kop, inhoud):
        lengte, uit = len(inhoud), bytearray([kop])
        while True:
            byte = lengte % 128
            lengte //= 128
            uit.append(byte | (0x80 if lengte else 0))
            if not lengte:
                break
        return bytes(uit) + inhoud

    def _lees(self, n, geduld=False):
        """geduld=True: midden in een pakket bij een time-out blijven wachten (max. ± 30 s), anders raakt de
        stroom uit de pas. Alleen de eerste byte van een pakket mag 'niets binnen' betekenen."""
        data, pogingen = b"", 0
        while len(data) < n:
            try:
                stuk = self.sock.recv(n - len(data))
            except (TimeoutError, OSError) as e:
                if geduld and (isinstance(e, TimeoutError) or "timed out" in str(e)) and pogingen < 6:
                    pogingen += 1
                    continue
                raise
            if not stuk:
                raise ConnectionError("verbinding gesloten")
            data += stuk
        return data

    def _lees_pakket(self):
        kop = self._lees(1)[0]
        lengte, factor = 0, 1
        while True:
            b = self._lees(1, geduld=True)[0]
            lengte += (b & 0x7F) * factor
            factor *= 128
            if not b & 0x80:
                break
        return kop, self._lees(lengte, geduld=True) if lengte else b""

    def _stuur(self, data):
        with self.lock:
            if not self.sock:
                raise ConnectionError("niet verbonden")
            self.sock.sendall(data)

    # --- verbinden
    def _verbind(self):
        import socket
        s = socket.create_connection((self.host, self.poort), timeout=10)
        vlaggen = 0x02 | 0x04 | 0x20  # clean session, will, will retain
        if self.gebruiker:
            vlaggen |= 0x80
        if self.wachtwoord:
            vlaggen |= 0x40
        kop = self._tekst("MQTT") + bytes([4, vlaggen]) + (60).to_bytes(2, "big")
        inhoud = self._tekst(self.client_id) + self._tekst(self.will_topic) + self._tekst("offline")
        if self.gebruiker:
            inhoud += self._tekst(self.gebruiker)
        if self.wachtwoord:
            inhoud += self._tekst(self.wachtwoord)
        self.sock = s
        s.sendall(self._pakket(0x10, kop + inhoud))
        soort, data = self._lees_pakket()
        if soort >> 4 != 2 or len(data) < 2 or data[1] != 0:
            code = data[1] if len(data) > 1 else "?"
            raise ConnectionError(f"broker weigert de verbinding (code {code}: "
                                  f"{'verkeerde gebruiker of wachtwoord' if code in (4, 5) else 'onbekend'})")
        s.settimeout(5)

    def abonneer(self, topic):
        if topic not in self.abonnementen:
            self.abonnementen.append(topic)
        if self.verbonden:
            self._abonneer(topic)

    def _abonneer(self, topic):
        self._pid = self._pid % 65000 + 1
        self._stuur(self._pakket(0x82, self._pid.to_bytes(2, "big") + self._tekst(topic) + b"\x00"))

    def publiceer(self, topic, inhoud, bewaren=False):
        if not self.verbonden:
            return False
        if not isinstance(inhoud, (bytes, str)):
            inhoud = json.dumps(inhoud, ensure_ascii=False)
        if isinstance(inhoud, str):
            inhoud = inhoud.encode("utf-8")
        try:
            self._stuur(self._pakket(0x30 | (1 if bewaren else 0), self._tekst(topic) + inhoud))
            return True
        except OSError as e:
            self._weg(e)
            return False

    def _weg(self, e):
        if self.verbonden:
            log.warning("MQTT-verbinding verbroken: %s", e)
        self.verbonden = False
        self.fout = str(e)
        with self.lock:
            try:
                if self.sock:
                    self.sock.close()
            except OSError:
                pass
            self.sock = None

    def lus(self):
        wacht = 5
        while not self.stop.is_set():
            try:
                self._verbind()
                self.verbonden, self.fout, wacht = True, None, 5
                log.info("MQTT verbonden met %s:%s", self.host, self.poort)
                self.publiceer(self.will_topic, "online", bewaren=True)
                for t in self.abonnementen:
                    self._abonneer(t)
                self.bij_verbinden()
                laatst_ping = time.time()
                while not self.stop.is_set():
                    if time.time() - laatst_ping >= 30:
                        self._stuur(b"\xc0\x00")
                        laatst_ping = time.time()
                    try:
                        kop, data = self._lees_pakket()
                    except TimeoutError:
                        continue
                    except OSError as e:
                        if "timed out" in str(e):
                            continue
                        raise
                    if kop >> 4 == 3:  # PUBLISH
                        n = int.from_bytes(data[:2], "big")
                        topic = data[2:2 + n].decode("utf-8", "replace")
                        rest = data[2 + n:]
                        if (kop >> 1) & 0x03:
                            rest = rest[2:]  # packet id bij QoS > 0
                        try:
                            self.bij_bericht(topic, rest.decode("utf-8", "replace"))
                        except Exception as e:  # noqa: BLE001
                            log.warning("MQTT-bericht %s verwerken mislukt: %s", topic, e)
            except Exception as e:  # noqa: BLE001
                self._weg(e)
                self.stop.wait(wacht)
                wacht = min(wacht * 2, 120)

    def start(self):
        threading.Thread(target=self.lus, daemon=True).start()

    def sluiten(self):
        self.publiceer(self.will_topic, "offline", bewaren=True)
        self.stop.set()
        try:
            self._stuur(b"\xe0\x00")
        except OSError:
            pass
        self._weg("gestopt")


MQTT_BASIS = "kwartiermeester"
MQTT_MODI = {"zon": "Zon", "slim": "Slim", "snel": "Snel", "uit": "Uit"}
# (soort, sleutel, naam, extra) – sleutel is ook het veld in het state-bericht of de instelling
MQTT_ENTITEITEN = [
    ("sensor", "prognose", "Verwacht kwartiergemiddelde", {"unit_of_measurement": "W", "device_class": "power", "state_class": "measurement", "icon": "mdi:timer-sand"}),
    ("sensor", "budget", "Budget rest van het kwartier", {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:gauge"}),
    ("sensor", "doel_nu", "Doel nu", {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:target"}),
    ("sensor", "maandpiek", "Maandpiek", {"unit_of_measurement": "W", "device_class": "power", "state_class": "measurement", "icon": "mdi:chart-bell-curve"}),
    ("sensor", "net", "Net (+ afname, − injectie)", {"unit_of_measurement": "W", "device_class": "power", "state_class": "measurement", "icon": "mdi:transmission-tower"}),
    ("sensor", "prijs", "Stroomprijs all-in", {"unit_of_measurement": "EUR/kWh", "icon": "mdi:currency-eur", "suggested_display_precision": 3}),
    ("sensor", "injectieprijs", "Injectieprijs", {"unit_of_measurement": "EUR/kWh", "icon": "mdi:cash-plus", "suggested_display_precision": 3}),
    ("sensor", "sessie_kwh", "Laadsessie geladen", {"unit_of_measurement": "kWh", "device_class": "energy", "icon": "mdi:ev-station", "suggested_display_precision": 1}),
    ("switch", "testmodus", "Testmodus (niets sturen)", {"icon": "mdi:test-tube"}),
    ("sensor", "laadpaal", "Laadpaal", {"icon": "mdi:ev-station"}),
    ("sensor", "laadvermogen", "Laadvermogen doel", {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:ev-plug-type2"}),
    ("sensor", "batterij", "Batterij", {"icon": "mdi:home-battery"}),
    ("sensor", "besparing_maand", "Opgeleverd deze maand", {"unit_of_measurement": "EUR", "device_class": "monetary", "icon": "mdi:piggy-bank", "suggested_display_precision": 2}),
    ("sensor", "besparing_jaar", "Opgeleverd dit jaar", {"unit_of_measurement": "EUR", "device_class": "monetary", "icon": "mdi:piggy-bank-outline", "suggested_display_precision": 2}),
    ("binary_sensor", "negatieve_prijs", "Negatieve prijs", {"icon": "mdi:cash-minus"}),
    ("binary_sensor", "piek_dreigt", "Kwartierpiek dreigt", {"device_class": "problem"}),
    ("select", "lp_modus", "Laadmodus", {"options": list(MQTT_MODI.values()), "icon": "mdi:car-electric"}),
    ("select", "bat_bron", "Huis gebruikt", {"options": ["Automatisch", "Net", "Batterij"], "icon": "mdi:home-lightning-bolt"}),
    ("switch", "actief", "Beheer actief", {"icon": "mdi:shield-check"}),
    ("switch", "bat_sparen", "Batterij sparen voor dure uren", {"icon": "mdi:battery-clock"}),
    ("switch", "bat_netladen", "Batterij goedkoop netladen", {"icon": "mdi:battery-charging-high"}),
    ("switch", "bat_netladen_nu", "Batterij nu laden van het net", {"icon": "mdi:battery-arrow-up"}),
    ("switch", "maanddoel_slim", "Slim maanddoel", {"icon": "mdi:calendar-month"}),
    ("switch", "neg_actief", "Bescherming negatieve prijzen", {"icon": "mdi:cash-minus"}),
    ("switch", "vakantie", "Vakantiemodus", {"icon": "mdi:palm-tree"}),
    ("switch", "lamp_actief", "Netlamp", {"icon": "mdi:lightbulb-on"}),
    ("sensor", "update", "Nieuwe versie", {"icon": "mdi:update"}),
    # Voor widgets op je gsm (Home Assistant-app): korte, kant-en-klare waarden
    ("sensor", "samenvatting", "Samenvatting", {"icon": "mdi:view-dashboard-variant"}),
    ("sensor", "kwartier_nu", "Kwartier tot nu", {"unit_of_measurement": "W", "device_class": "power", "state_class": "measurement", "icon": "mdi:timer-outline"}),
    ("sensor", "piek_procent", "Kwartier t.o.v. doel", {"unit_of_measurement": "%", "state_class": "measurement", "icon": "mdi:gauge"}),
    ("sensor", "batterij_soc", "Thuisbatterij", {"unit_of_measurement": "%", "device_class": "battery", "state_class": "measurement"}),
    ("sensor", "auto_soc", "Auto batterij", {"unit_of_measurement": "%", "device_class": "battery", "state_class": "measurement", "icon": "mdi:car-electric"}),
    ("sensor", "groen", "Groen op het net", {"unit_of_measurement": "%", "state_class": "measurement", "icon": "mdi:leaf"}),
    ("number", "doel_w", "Doel kwartierpiek", {"min": 2500, "max": 20000, "step": 100, "mode": "box", "unit_of_measurement": "W", "icon": "mdi:target"}),
]


# ---------------------------------------------------------------------------
#  Webserver
# ---------------------------------------------------------------------------
def geheim_laden():
    """Willekeurig geheim voor de pincode-cookie, één keer aangemaakt en bewaard in de datamap."""
    pad = os.path.join(DATA_DIR, "geheim.key")
    try:
        with open(pad, "rb") as f:
            data = f.read()
        if len(data) >= 32:
            return data
    except FileNotFoundError:
        pass
    data = secrets.token_bytes(32)
    fd = os.open(pad + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(pad + ".tmp", pad)
    return data


# Instellingen die we in het logboek zetten als ze via het dashboard veranderen (wie zette wat aan?)
LOG_INSTELLINGEN = ("bat_netladen_nu", "bat_bron", "actief", "testmodus", "bat_netladen", "bat_sparen", "bat_verkopen", "lp_modus", "vakantie",
                    "batterij_sturen", "doel_w", "airco_nacht", "airco_nacht_uur", "lamp_actief")


def maak_handler(regelaar):
    geheim = geheim_laden()
    mislukt = {}  # IP → tijdstippen van foute pincodes

    class Handler(BaseHTTPRequestHandler):
        server_version = "Capaciteit/" + VERSIE

        def log_message(self, fmt, *args):
            log.debug("web: " + fmt, *args)

        def _json(self, data, code=200):
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _bestand_type(self, naam):
            return {"png": "image/png", "json": "application/manifest+json", "html": "text/html; charset=utf-8"}.get(
                naam.rsplit(".", 1)[-1], "application/octet-stream")

        def _ingress(self):
            # Alleen echte ingress: via de Supervisor (172.30.32.2) én met de ingress-header
            return bool(self.headers.get("X-Ingress-Path")) and self.client_address[0] == "172.30.32.2"

        def _pin_cookie(self, pin):
            # HMAC met een geheim dat alleen op deze installatie bestaat: zonder dat geheim kan niemand de
            # cookie voor een pincode zelf uitrekenen (en zo de vertraging bij /login omzeilen).
            return hmac.new(geheim, ("kwartiermeester:" + pin).encode(), hashlib.sha256).hexdigest()

        def _toegang(self):
            pin = regelaar.settings.get("toegang_pin") or ""
            if not pin or self._ingress():
                return True
            koekjes = SimpleCookie()
            try:
                koekjes.load(self.headers.get("Cookie") or "")
            except CookieError:
                return False
            gegeven = koekjes["km_pin"].value if "km_pin" in koekjes else ""
            return hmac.compare_digest(gegeven.encode(), self._pin_cookie(pin).encode())

        def _vreemde_herkomst(self):
            """CSRF: een POST vanaf een andere website (Origin ≠ Host) weigeren. Via ingress zit Home Assistant
            ervoor (eigen login); daar is de Host intern en klopt die vergelijking niet."""
            if self._ingress():
                return False
            herkomst = self.headers.get("Origin")
            if not herkomst:
                return False
            # Achter een reverse proxy kan de Host intern zijn; dan telt X-Forwarded-Host.
            hosts = {(self.headers.get(h) or "").split(",")[0].strip().lower() for h in ("Host", "X-Forwarded-Host")}
            return urlparse(herkomst).netloc.lower() not in hosts - {""}

        def _ip(self):
            return self.client_address[0]

        def _geblokkeerd(self):
            nu = time.time()
            pogingen = [t for t in mislukt.get(self._ip(), []) if nu - t < 15 * 60]
            mislukt[self._ip()] = pogingen
            return len(pogingen) >= 10

        def _login(self, fout=""):
            body = LOGIN_HTML.replace("__FOUT__", f'<div class="f">{fout}</div>' if fout else "").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _download(self, body, type_, naam):
            self.send_response(200)
            self.send_header("Content-Type", type_)
            self.send_header("Content-Disposition", f'attachment; filename="{naam}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _bestand(self, naam, type_):
            try:
                with open(os.path.join(WEB_DIR, naam), "rb") as f:
                    body = f.read()
            except FileNotFoundError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", type_)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            if url.path in ("/manifest.json", "/icon-180.png", "/icon-192.png", "/icon-512.png"):
                naam = url.path.lstrip("/")
                return self._bestand(naam, self._bestand_type(naam))
            if not self._toegang():
                if url.path.startswith("/api/"):
                    return self._json({"fout": "pincode nodig"}, 401)
                return self._login()
            if url.path in ("/", "/index.html"):
                return self._bestand("index.html", "text/html; charset=utf-8")
            if url.path == "/rapport/laden":
                q_ = parse_qs(url.query)
                body = regelaar.laadrapport_html(q_.get("maand", [""])[0], q_.get("wagen", [""])[0][:60]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if url.path in ("/gezin", "/gezin.html"):
                return self._bestand("gezin.html", "text/html; charset=utf-8")
            if url.path == "/api/gezin":
                return self._json(regelaar.gezin())
            if url.path == "/api/gas":
                return self._json(regelaar.gas_overzicht())
            if url.path == "/api/piekadvies":
                return self._json(regelaar.piekdoel_advies())
            if url.path == "/api/contractvergelijk":
                try:
                    dagen = min(max(int(float(parse_qs(url.query).get("dagen", ["90"])[0])), 7), 400)
                except ValueError:
                    dagen = 90
                return self._json(regelaar.contract_vergelijken(dagen))
            if url.path == "/api/samen":
                try:
                    return self._json(regelaar.samen_overzicht(time.time()))
                except Exception as e:  # noqa: BLE001
                    log.exception("Gezamenlijke planning mislukt")
                    return self._json({"fout": str(e)})
            if url.path == "/api/voorspelling":
                try:
                    return self._json(regelaar.bat_voorspelling(time.time()) or {})
                except Exception as e:  # noqa: BLE001
                    log.exception("Voorspelling mislukt")
                    return self._json({"fout": str(e)})
            if url.path == "/api/delen":
                d = getattr(regelaar, "delen", None)
                return self._json({"beschikbaar": bool(d and d.beschikbaar), "installatie": d.id if d else None,
                                   "status": d.status if d else {}, "voorbeeld": d.voorbeeld() if d else {}})
            if url.path == "/api/status":
                return self._json({**regelaar.status(), **regelaar.analyse_status()})
            if url.path == "/api/prijzen":
                return self._json(regelaar.prijsreeks())
            if url.path == "/api/kosten":
                return self._json(regelaar.kosten_overzicht())
            if url.path == "/api/toestellen":
                return self._json(regelaar.toestellen_overzicht())
            if url.path == "/api/entiteiten":
                return self._json(regelaar.entiteiten())
            if url.path == "/api/kwartieren":
                uren = float(parse_qs(url.query).get("uren", ["24"])[0])
                return self._json(regelaar.db.kwartieren(time.time() - uren * 3600))
            if url.path == "/api/maandpieken":
                return self._json(regelaar.db.maandpieken(13))
            if url.path == "/api/piekuitleg":
                return self._json(regelaar.piek_overzicht())
            if url.path == "/api/export.csv":
                soort = parse_qs(url.query).get("soort", ["dagen"])[0]
                body = regelaar.export_csv(soort).encode("utf-8")
                return self._download(body, "text/csv; charset=utf-8", f"kwartiermeester-{soort}-{lokale_tijd(time.time(), '%Y%m%d')}.csv")
            if url.path == "/api/sessies":
                return self._json(regelaar.sessies_overzicht())
            if url.path == "/api/piekuren":
                return self._json(regelaar.piekuren())
            if url.path in ("/api/vergelijk", "/api/watals"):
                dagen = min(max(int(float(parse_qs(url.query).get("dagen", ["30"])[0])), 1), 400)
                return self._json(regelaar.leveranciers_vergelijken(dagen) if url.path == "/api/vergelijk"
                                  else regelaar.wat_als(dagen))
            if url.path == "/api/fluvius":
                return self._json(regelaar.fluvius_vergelijken())
            if url.path == "/api/jaarkost":
                return self._json(regelaar.jaarkost())
            if url.path == "/api/factuur":
                id_ = (parse_qs(url.query).get("id") or [""])[0]
                try:
                    return self._json(regelaar.factuur_controle(id_) if id_ else {"facturen": regelaar.facturen()})
                except ValueError as e:
                    return self._json({"fout": str(e)}, 400)
            if url.path == "/api/zelfcontrole":
                return self._json(regelaar.zelfcontrole())
            if url.path == "/api/dashboard.yaml":
                return self._download(regelaar.dashboard_yaml().encode("utf-8"), "text/yaml; charset=utf-8",
                                      "kwartiermeester-dashboard.yaml")
            if url.path == "/api/gebeurtenissen":
                q = parse_qs(url.query)
                dagen = min(max(float((q.get("dagen") or ["7"])[0]), 0.01), LOGBOEK_DAGEN)
                soort = (q.get("soort") or [""])[0]
                soort = soort if soort in ("batterij", "airco", "laadpaal", "piek", "instelling", "test", "algemeen") else ""
                zoek = (q.get("zoek") or [""])[0][:60]
                return self._json({"dagen_bewaard": LOGBOEK_DAGEN,
                                   "items": regelaar.db.gebeurtenissen(time.time() - dagen * 86400, soort, zoek)})
            if url.path == "/api/batterij":
                return self._json(regelaar.batterij_gezondheid())
            if url.path == "/api/backup":
                body = json.dumps(regelaar.backup(), indent=2, ensure_ascii=False).encode("utf-8")
                return self._download(body, "application/json", f"kwartiermeester-backup-{lokale_tijd(time.time(), '%Y%m%d')}.json")
            self.send_error(404)

        def do_POST(self):  # noqa: N802
            pad = urlparse(self.path).path
            if self._vreemde_herkomst():
                return self._json({"fout": "verzoek van een andere website geweigerd"}, 403)
            if pad == "/login":
                if self._geblokkeerd():
                    time.sleep(1.5)
                    return self._login("Te veel foute pogingen. Probeer het over een kwartier opnieuw.")
                lengte = int(self.headers.get("Content-Length", 0))
                pin = (parse_qs(self.rfile.read(lengte).decode()).get("pin") or [""])[0].strip()
                juist = regelaar.settings.get("toegang_pin") or ""
                if juist and hmac.compare_digest(pin.encode(), juist.encode()):
                    mislukt.pop(self._ip(), None)
                    self.send_response(303)
                    self.send_header("Set-Cookie", f"km_pin={self._pin_cookie(juist)}; Path=/; Max-Age=31536000; SameSite=Lax; HttpOnly")
                    self.send_header("Location", "./")
                    self.end_headers()
                    return None
                mislukt.setdefault(self._ip(), []).append(time.time())
                time.sleep(1.5)  # vertraagt raden
                return self._login("Verkeerde pincode")
            if not self._toegang():
                return self._json({"fout": "pincode nodig"}, 401)
            # JSON-routes alleen met Content-Type application/json: zo'n verzoek kan een andere website niet
            # zomaar sturen (de browser vraagt eerst toestemming, en die geven we niet).
            if pad in ("/api/herstel", "/api/zoeken", "/api/instellingen", "/api/nettarief", "/api/meting_negeren",
                       "/api/zon_normaal", "/api/factuur") and \
                    not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                return self._json({"fout": "Content-Type application/json verwacht"}, 415)
            if pad == "/api/herstel":
                try:
                    lengte = int(self.headers.get("Content-Length", 0))
                    return self._json(regelaar.herstellen(json.loads(self.rfile.read(lengte) or b"{}")))
                except (ValueError, TypeError) as e:
                    return self._json({"fout": str(e)}, 400)
            if pad == "/api/historiek":
                regelaar.settings["historiek_gedaan"] = False
                threading.Thread(target=regelaar.historiek_ophalen, daemon=True).start()
                return self._json({"ok": True})
            if pad == "/api/fluvius":
                try:
                    lengte = int(self.headers.get("Content-Length", 0))
                    if lengte > 30 * 1024 * 1024:
                        raise ValueError("bestand te groot")
                    ruw = self.rfile.read(lengte)
                    try:
                        tekst = ruw.decode("utf-8")
                    except UnicodeDecodeError:
                        tekst = ruw.decode("latin-1")
                    return self._json(regelaar.fluvius_inlezen(tekst))
                except (ValueError, TypeError) as e:
                    return self._json({"fout": str(e)}, 400)
            if pad == "/api/backup_nu":
                try:
                    return self._json({"ok": True, "pad": regelaar.backup_bewaren()})
                except Exception as e:  # noqa: BLE001
                    return self._json({"fout": str(e)}, 500)
            if pad == "/api/update":
                try:
                    regelaar.update_controleren()
                    return self._json({"ok": True, "update": regelaar.update_beschikbaar})
                except Exception as e:  # noqa: BLE001
                    return self._json({"fout": f"GitHub niet bereikbaar: {e}"}, 502)
            if pad == "/api/noodrem":
                return self._json(regelaar.noodrem_installeren())
            if pad == "/api/airco":
                if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                    return self._json({"fout": "Content-Type application/json verwacht"}, 415)
                try:
                    lengte = int(self.headers.get("Content-Length", 0))
                    return self._json(regelaar.airco_bedienen(json.loads(self.rfile.read(lengte) or b"{}")))
                except (ValueError, TypeError, KeyError, RuntimeError) as e:
                    return self._json({"fout": str(e)}, 400)
            if pad == "/api/zon_normaal":
                self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
                return self._json(regelaar.zonalarm_normaal())
            if pad == "/api/meting_negeren":
                try:
                    lengte = int(self.headers.get("Content-Length", 0))
                    data = json.loads(self.rfile.read(lengte) or b"{}")
                    return self._json(regelaar.waak_negeren([str(x) for x in data.get("entiteiten") or []][:50], data.get("aan", True)))
                except (ValueError, TypeError, AttributeError) as e:
                    return self._json({"fout": str(e)}, 400)
            if pad == "/api/factuur":
                try:
                    lengte = int(self.headers.get("Content-Length", 0))
                    data = json.loads(self.rfile.read(lengte) or b"{}")
                    if data.get("weg"):
                        regelaar.factuur_verwijderen(str(data["weg"]))
                        return self._json({"ok": True})
                    return self._json(regelaar.factuur_controle(regelaar.factuur_bewaren(data.get("factuur"))["id"]))
                except (ValueError, TypeError, AttributeError) as e:
                    return self._json({"fout": str(e)}, 400)
            if pad == "/api/testmelding":
                return self._json(regelaar.testmelding())
            if pad == "/api/nettarief":
                try:
                    return self._json(regelaar.nettarief_overnemen())
                except ValueError as e:
                    return self._json({"fout": str(e)}, 400)
            if urlparse(self.path).path == "/api/zoeken":
                lengte = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(lengte) or b"{}")
                return self._json(regelaar.automatisch_zoeken(bool(data.get("alles"))))
            if urlparse(self.path).path != "/api/instellingen":
                return self.send_error(404)
            try:
                lengte = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(lengte) or b"{}")
                if not isinstance(data, dict):
                    raise ValueError("verwacht een object met instellingen")
                uit = regelaar.instellingen_bijwerken(data)
                for k in LOG_INSTELLINGEN:
                    if k in data:
                        regelaar.gebeurtenis(f"Via dashboard: {k} → {data[k]}")
                return self._json(uit)
            except (ValueError, TypeError, KeyError) as e:
                return self._json({"fout": str(e)}, 400)

    return Handler


# ---------------------------------------------------------------------------
#  Start
# ---------------------------------------------------------------------------
def supervisor_get(cfg, pad):
    req = urllib.request.Request("http://supervisor" + pad,
                                 headers={"Authorization": "Bearer " + cfg["ha_token"]})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())["data"]


def mqtt_zoeken(cfg):
    """MQTT-broker: eerst uit de configuratie (mqtt_host…), anders van de Supervisor (Mosquitto-add-on)."""
    if cfg.get("mqtt_host"):
        return {"host": cfg["mqtt_host"], "port": cfg.get("mqtt_port", 1883),
                "username": cfg.get("mqtt_gebruiker"), "password": cfg.get("mqtt_wachtwoord")}
    if not ADDON:
        return None
    try:
        info = supervisor_get(cfg, "/services/mqtt")
        log.info("MQTT-broker gevonden: %s:%s", info.get("host"), info.get("port"))
        return info
    except Exception as e:  # noqa: BLE001
        log.info("Geen MQTT-broker gevonden (%s) – sensoren gaan rechtstreeks naar Home Assistant", e)
        return None


def lan_ip_zoeken(cfg):
    if not ADDON:
        return None
    try:
        for intf in supervisor_get(cfg, "/network/info").get("interfaces", []):
            adressen = (intf.get("ipv4") or {}).get("address") or []
            if intf.get("primary") and adressen:
                return adressen[0].split("/")[0]
    except Exception as e:  # noqa: BLE001
        log.info("IP-adres niet opgehaald: %s", e)
    return None


def addon_hostnaam(cfg):
    """Naam waarmee Home Assistant deze add-on bereikt (bv. 'a1b2c3d4-capaciteit')."""
    if not ADDON:
        return lan_ip_zoeken(cfg)
    try:
        return supervisor_get(cfg, "/addons/self/info").get("hostname")
    except Exception:  # noqa: BLE001
        return None


def addon_slug_zoeken(cfg):
    if not ADDON:
        return "local_capaciteit"
    try:
        return supervisor_get(cfg, "/addons/self/info").get("slug") or "local_capaciteit"
    except Exception:  # noqa: BLE001
        return "local_capaciteit"


def host_poort_zoeken(cfg):
    if not ADDON:
        return cfg["poort"]
    try:
        netwerk = supervisor_get(cfg, "/addons/self/info").get("network") or {}
        if "8095/tcp" in netwerk and not netwerk.get("8095/tcp"):
            return None  # poort staat dicht
    except Exception:  # noqa: BLE001
        pass
    try:
        poort = (supervisor_get(cfg, "/addons/self/info").get("network") or {}).get("8095/tcp")
        if poort:
            return int(poort)
    except Exception as e:  # noqa: BLE001
        log.info("Poort niet opgehaald: %s", e)
    return cfg["poort"]


def config_laden():
    if not ADDON:
        return JsonBestand(CONFIG_PATH, DEFAULT_CONFIG).laden()
    cfg = dict(DEFAULT_CONFIG)
    with open(ADDON_OPTIES, encoding="utf-8") as f:
        for sleutel, waarde in json.load(f).items():
            if sleutel in cfg and waarde not in (None, ""):
                cfg[sleutel] = waarde
    cfg["ha_url"] = "http://supervisor/core"
    cfg["ha_token"] = os.environ["SUPERVISOR_TOKEN"]
    cfg["poort"] = 8095
    return cfg


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    os.makedirs(DATA_DIR, exist_ok=True)
    cfg = config_laden()
    lokaal = None
    if cfg.get("huawei_host"):
        unit = cfg.get("huawei_unit")
        lokaal = bronnen.HuaweiLokaal(cfg["huawei_host"], cfg.get("huawei_poort") or 502, 1 if unit is None else unit,
                                      gebruiker=cfg.get("huawei_gebruiker"), wachtwoord=cfg.get("huawei_wachtwoord"))
        if int(cfg.get("huawei_proxy_poort") or 0):
            lokaal.proxy = bronnen.ModbusProxy(lokaal.client, int(cfg["huawei_proxy_poort"]))
            lokaal.proxy_host = addon_hostnaam(cfg)
        log.info("Huawei rechtstreeks via Modbus TCP: %s:%s (unit %s)", cfg["huawei_host"],
                 cfg.get("huawei_poort") or 502, lokaal.client.unit)
    if (not cfg["ha_token"] or "PLAK" in cfg["ha_token"]) and not lokaal:
        log.error("Vul ha_url en ha_token in %s in, of huawei_host voor gebruik zonder Home Assistant.", CONFIG_PATH)
        sys.exit(1)

    prijzen = Prijzen()
    regelaar = Regelaar(
        cfg,
        JsonBestand(os.path.join(DATA_DIR, "instellingen.json"), DEFAULT_SETTINGS),
        JsonBestand(os.path.join(DATA_DIR, "state.json"), {}),
        Database(os.path.join(DATA_DIR, "capaciteit.db")),
        HomeAssistant(cfg["ha_url"], cfg["ha_token"], lokaal),
        prijzen,
    )

    stop = threading.Event()

    def bij_stop(*_):
        regelaar.stoppen = True  # de lopende stap stuurt niets nieuws meer, zodat afsluiten() snel aan bod komt
        stop.set()
    signal.signal(signal.SIGTERM, bij_stop)
    signal.signal(signal.SIGINT, bij_stop)

    def prijzen_lus():
        while not stop.is_set():
            try:
                regelaar.prijzen_bijwerken(time.time())
            except Exception as e:  # noqa: BLE001
                log.warning("Prijzen bijwerken mislukt: %s", e)
            stop.wait(60)

    server = ThreadingHTTPServer(("0.0.0.0", int(cfg["poort"])), maak_handler(regelaar))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=prijzen_lus, daemon=True).start()
    regelaar.gebeurtenis(f"Gestart (versie {VERSIE})")
    try:
        regelaar.netkosten_aanvullen()  # vóór de eerste stap: daarna telt vandaag verder
    except Exception as e:  # noqa: BLE001
        log.warning("Kost van auto en netladen aanvullen mislukt: %s", e)
    regelaar.lan_ip = lan_ip_zoeken(cfg)
    regelaar.host_poort = host_poort_zoeken(cfg)
    regelaar.addon_slug = addon_slug_zoeken(cfg)
    try:
        regelaar.detecteren(forceer=True)
    except Exception as e:  # noqa: BLE001
        log.exception("Entiteiten zoeken mislukt – ik ga verder en probeer het later opnieuw: %s", e)
    regelaar.mqtt_starten(mqtt_zoeken(cfg))
    threading.Thread(target=lambda: (time.sleep(20), regelaar.historiek_ophalen()), daemon=True).start()

    def detail_start():
        time.sleep(60)
        try:
            regelaar.detail_historiek()
        except Exception as e:  # noqa: BLE001
            log.info("Kwartierdetails aanvullen: %s", e)
        try:
            regelaar.gas_historiek()
        except Exception as e:  # noqa: BLE001
            log.info("Gas aanvullen: %s", e)
    threading.Thread(target=detail_start, daemon=True).start()

    def update_lus():
        stop.wait(120)
        while not stop.is_set():
            try:
                regelaar.update_controleren()
            except Exception as e:  # noqa: BLE001
                log.info("Nieuwe versie zoeken: %s", e)
            stop.wait(6 * 3600)
    threading.Thread(target=update_lus, daemon=True).start()
    def groen_lus():
        while not stop.is_set():
            try:
                regelaar.groen_ophalen()
            except Exception as e:  # noqa: BLE001
                log.info("Groen laden: voorspelling ophalen mislukt: %s", e)
            try:
                regelaar._temp_voorspelling_ophalen(time.time())
            except Exception as e:  # noqa: BLE001
                log.info("Weervoorspelling: %s", e)
            stop.wait(1800)
    threading.Thread(target=groen_lus, daemon=True).start()
    regelaar.delen = delen.Delen(CENTRALE_URL, os.path.join(DATA_DIR, "delen.json"), VERSIE, regelaar)
    threading.Thread(target=regelaar.delen.lus, args=(stop,), daemon=True).start()
    regelaar.logo_installeren()
    if not regelaar.settings.get("auto_zoeken_gedaan"):
        try:
            regelaar.automatisch_zoeken()  # eerste start: lege velden invullen
        except Exception as e:  # noqa: BLE001
            log.warning("Automatisch zoeken mislukt: %s", e)
        regelaar.settings["auto_zoeken_gedaan"] = True
        regelaar.settings_bestand.bewaren(regelaar.settings)

    while not stop.is_set():
        start = time.time()
        regelaar.stap()
        stop.wait(max(cfg["interval_s"] - (time.time() - start), 0.5))

    log.info("Afsluiten…")
    regelaar.afsluiten()
    server.shutdown()


if __name__ == "__main__":
    main()
