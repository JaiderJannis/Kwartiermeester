# Wijzigingen

## 5.59.0
- **De kleur van je lamp op het Overzicht**, met wat ze betekent. Je ziet er ook of de lamp uit staat of niet bereikbaar is. Tik erop voor de instellingen.

## 5.58.0
- **De kost van de auto en van netladen bleef op € 0 staan** als je een afnameteller (kWh) gekoppeld had. Dat is opgelost. "Opgeleverd" (batterij en slim laden) was daardoor te hoog en wordt dus lager.
- Voorbije dagen worden bij de eerste start aangevuld, met de prijs van de kwartieren waarin geladen werd. Zijn die kwartieren niet bewaard, dan telt de gemiddelde netprijs van die dag.
- Wat de batterij aan het net verkocht, werd niet geteld als je een injectieteller had. Dat telt vanaf nu mee; vroegere verkoop is niet meer te achterhalen.

## 5.57.0
- **Verbruik en kost per toestel** (tabblad Verbruikers): per maand hoeveel kWh elk toestel met een vermogensensor (slimme stekker) verbruikte en wat dat kostte, het duurste bovenaan. Je ziet ook hoeveel er van de zon, de batterij en het net kwam, en wat hetzelfde verbruik zonder zon en batterij gekost had.
- Airco's zonder meter tellen mee met het vermogen dat je zelf invulde. Daar staat "schatting" bij.
- Het tellen begint bij deze versie; eerdere maanden zijn er niet.

## 5.56.0
- **Wat rijden kost** (tabblad Laadpaal): per wagen de kost per 100 km over de laatste 30 dagen of het laatste jaar. Je ziet het gemengd zoals je echt laadde, en apart op alleen netstroom en op alleen eigen stroom (zon en thuisbatterij), met de teruglevering die je daarvoor misliep.
- Het laadverlies telt mee: gemeten uit je eigen laadsessies als de wagen een batterijsensor heeft, anders geschat op 10 %. Kies bij de wagen ook de kilometerstand, dan rekent Kwartiermeester met je echte verbruik.

## 5.55.0
- **Herinnering om de auto in te steken.** Elke avond om 20 u kijkt Kwartiermeester of een wagen die binnen de 30 uur vertrekt nog moet laden en niet aan de laadpaal hangt. Dan krijg je één melding met het vertrekuur en het batterij-%. Hangt de andere wagen eraan, dan zegt hij dat je moet wisselen.
- **Tip bij veel zon:** is er morgen minstens 8 kWh zon over (na je huis en de thuisbatterij) en hangt er geen wagen aan de laadpaal, dan zegt hij welke wagen je best aanhangt.
- Het uur kiezen of uitzetten doe je bij Instellingen → Meldingen. Daar zie je ook per wagen of hij aan de laadpaal hangt. Wie enkel meldingen over zijn eigen wagen wil, krijgt ook enkel daarvoor een herinnering.

## 5.54.0
- **Uitleg bij elke nieuwe piek.** Je ziet wat er in dat kwartier draaide (auto, airco's, toestellen met een meter, de rest van het huis), wat je batterij deed en wat de piek had voorkomen. Bijvoorbeeld: de auto trager laden, of wat meer in de batterij overhouden.
- De uitleg staat in de melding "Nieuwe maandpiek", op het Overzicht bij Hoogste kwartier deze maand, in het logboek en op het tabblad Verbruik bij **Wat veroorzaakte je pieken?**
- Oudere pieken krijgen ook uitleg als hun kwartierdetails bewaard zijn. Je toestellen staan daar niet apart bij.

## 5.53.0
- **📆 Verwachte jaarkost naast je voorschot** (tabblad Verbruik): vul in wat je per maand betaalt en wanneer je afrekeningsjaar begint. Je ziet wat het jaar waarschijnlijk kost, of je moet bijbetalen of geld terugkrijgt, en welk voorschot wel past.
- De voorbije dagen rekent hij zoals de factuurcontrole. De komende dagen schat hij met je verbruik van een jaar eerder, bijgesteld met je laatste zes weken. Daarvoor zijn je Fluvius-kwartiertotalen van het voorbije jaar nodig.
- Betaal je één voorschot voor stroom en gas samen, dan telt het gas mee.

## 5.52.0
- **🧾 Factuurcontrole** (tabblad Analyse): vul de periode en de bedragen van je afrekening in, en Kwartiermeester legt ze regel per regel naast zijn eigen berekening. Je ziet wat klopt, wat afwijkt en waar het waarschijnlijk aan ligt.
- **Verkeerde opslag valt op:** wijkt de prijs per kWh af, dan zie je welke opslag bij je factuur past en welke er bij je contract staat.
- Nettarief, heffingen en databeheer worden vergeleken met de officiële tarieven van 2026 en 2027. Kies daarvoor je netgebied bij Instellingen → Prijzen.
- Je hoeft niet alles in te vullen. Ingevulde facturen worden bewaard en zitten mee in je back-up.

## 5.51.0
- **Je ziet het als een netlamp onbereikbaar is** (bv. een ESPHome-lamp zonder wifi), bij Instellingen → Lamp en in het logboek. Komt ze terug, dan krijgt ze vanzelf weer de juiste kleur. Vroeger bleef ze uit of op de oude kleur tot er iets veranderde.

## 5.44.0
- **De lamp verkleurt vloeiend** in plaats van ineens, ook als ze dat zelf niet kan. Standaard duurt dat 3 seconden; aanpassen kan bij Instellingen → Lamp (0 = meteen).

## 5.38.0
- **Alarm als je panelen te weinig opbrengen.** Elke ochtend vergelijkt Kwartiermeester de voorbije zonnige dagen met de zonnevoorspelling en met wat jouw panelen normaal halen. Blijven ze vier zonnige dagen na elkaar onder 65 % van normaal (of zes onder 75 %), dan krijg je een melding (onderwerp Problemen) en een kader op het overzicht met wat je kan nakijken. Leveren ze bijna niets, dan al na twee zonnige dagen.
- Grijze dagen tellen niet mee, en uren waarin de omvormer begrensd was door een negatieve prijs of niet gemeten werd ook niet.
- Brengen de panelen weer normaal op, dan hoor je dat ook. De voorspelling vergeet dan de dagen van het defect.
- Is de lagere opbrengst blijvend (bv. nieuwe schaduw), kies dan **Dit is normaal**. Uitzetten kan bij Batterij → Zonnevoorspelling.
- Het versienummer in de add-on zelf stond nog op 5.32.0, waardoor je een melding over een nieuwe versie kon blijven krijgen. Dat is rechtgezet.

## 5.37.0
- **Lamp die je verbruik toont.** Kies bij Instellingen → Lamp een of meer kleurenlampen. Groen = je levert terug, wit = bijna niets, blauw = tot 2.500 W van het net, geel = tot 4.000 W, rood = meer. De grenzen en de helderheid overdag, 's avonds en 's nachts kan je aanpassen. Dit vervangt de Node-RED-flow "RGB Netverbruik indicator".
- **Minder vaak onterecht groen dan in Node-RED.** De lamp wordt pas groen als je 30 seconden teruglevert, geel is oranjer gemaakt (zuiver geel lijkt op veel ledlampen groen), en Kwartiermeester kijkt na of de lamp de juiste kleur toont en verbetert ze anders.
- **Fel rood als je kwartierpiek dreigt**, en als je dat wil groen bij goedkope stroom (staat standaard uit).
- **Melding als de stroomprijs weer normaal is** na een negatieve prijs. Wordt de prijs binnen het uur opnieuw negatief, dan blijft het stil.
- Nieuwe schakelaar **Netlamp** in Home Assistant (via MQTT). De lamp staat standaard uit.

## 5.35.0
- **Vergeten airco's 's nachts uitzetten.** Zet bij Instellingen → Verbruikers de **nachtcontrole** aan en kies een uur. Kwartiermeester kijkt dan elke nacht welke airco's nog aan staan, zet ze uit en kijkt na of ze echt uit gingen. Lukt het niet meteen, dan probeert hij het tot drie keer.
- Je krijgt een melding als er een airco uitgezet is, of als dat niet lukte (Instellingen → Meldingen). Het staat ook in het logboek en op het tabblad Airco's.
- Moet een airco 's nachts aan blijven, zet dan bij die airco "'s Nachts uitzetten" af. Zet je een airco na de controle zelf weer aan, dan blijft hij die nacht aan.
- De nachtcontrole staat standaard uit.

## 5.32.0
- **Batterij, auto en airco's samen gepland.** Per kwartier kijkt Kwartiermeester hoeveel er onder je piekdoel nog vrij is naast het verwachte verbruik van je huis, en verdeelt dat: eerst de auto (die heeft een vertrekuur), dan de batterij, dan de airco's. De batterij rekent dus niet meer op kwartieren die de auto al inneemt, ook niet als die op Snel laadt of op Slim onder je prijsgrens.
- **Airco's voorverwarmen of voorkoelen:** tot 45 minuten voor de prijs duidelijk stijgt, als er plaats is onder je piekdoel. Alleen airco's die al aan staan met *Slim*, met de graden die je bij zon-overschot koos.
- **Nieuw op het Overzicht: "Samen gepland"**, een grafiek met huis, auto, batterij en airco's per kwartier en je piekdoel erbij.
- **Netladen kijkt niet meer over de eerstvolgende dure uren heen:** was de nacht erna goedkoper, dan sloeg de batterij het laden 's middags voor de avond soms over.
- De laadpaal maakt een begonnen kwartier af en start en stopt dus minder.
- Uitzetten kan bij Instellingen → Batterij → Samen plannen; dan werkt alles zoals voorheen.

## 5.29.0
- **Waarschuwing als een meting stilvalt:** Kwartiermeester kijkt elke minuut na of je netmeter, batterij, laadpaal, zonnepanelen, wagens, zonnevoorspelling en tellers nog waarden geven. Valt er een stil, dan krijg je één melding (onderwerp Problemen) en een kader op het overzicht: wat er stilligt, wat dat betekent en wat je kan doen. Werkt de meting weer, dan hoor je dat ook.
- Hij merkt ook een waarde die **vastzit**: bv. een batterij-% dat niet beweegt terwijl de batterij wel laadt, of het % van je wagen terwijl de laadpaal laadt.
- Met **Negeren tot hij weer werkt** verberg je de waarschuwing. Alles staat ook bij Instellingen → Controle, "Metingen lopen door".

## 5.28.0
- **Tarieven voor 2027.** Kies bij Instellingen → Prijzen je Fluvius-netgebied. Het capaciteitstarief gaat dan op 1 januari vanzelf over op het bedrag van 2027, en 2026 blijft aan de prijs van 2026 gerekend.
- **Knop "Tarieven 2027 overnemen":** past de opslag per kWh van je contract aan het nieuwe nettarief en de lagere accijns aan, als nieuw contract vanaf 1 januari. Je oude contract blijft staan.
- **Maandrapport laden:** het CREG-tarief voor januari tot maart 2027 zit erin (Vlaanderen € 0,3616, Brussel € 0,4136, Wallonië € 0,4188 per kWh). Het tarief van eind 2026 staat niet meer onder voorbehoud.

## 5.27.3
- **Temperatuur van morgen** verschijnt nu meteen na het kiezen van een weather-entiteit (voorheen pas na tot een half uur). Geeft de weerdienst geen dagvoorspelling, dan rekent Kwartiermeester het daggemiddelde uit de uurvoorspelling. Lukt het niet, dan zie je waarom als je over de temperatuur gaat.

## 5.27.2
- **Buitentemperatuur op het overzicht:** naast "Energie op dit moment" staat nu de temperatuur van nu, en met een weather-entiteit ook de verwachte temperatuur van morgen (bv. "🌡️ 4 °C · morgen ± 1 °C").

## 5.27.1
- Uitleg bij Instellingen → Meters → Buitentemperatuur: die wordt nu ook gebruikt om je stroomverbruik te voorspellen; een weather-entiteit geeft ook de temperatuur van morgen.

## 5.27.0
- **Weekoverzicht op zondagavond** (19 u, in plaats van maandagochtend): hoogste kwartier van de week (met dag en uur), je maandpiek tot nu tegenover je doel, wat je van het net nam en betaalde, wat zon, batterij en slim laden opbrachten, wat de auto laadde, hoe het zelflerend netladen bijstelde, en de goedkoopste en duurste momenten van morgen.

## 5.26.0
- **Welk piekdoel kost je het minst?** (tabblad Verbruik): met je eigen kwartieren van het voorbije jaar (tot 12 maanden) rekent Kwartiermeester per maanddoel uit wat het capaciteitstarief per jaar kost, het verschil met wat je echt betaalde, en hoeveel autoladen per maand naar een ander kwartier moet. Alleen de auto telt als verschuifbaar; een doel dat je huis zelf (oven, wasmachine) soms overschrijdt krijgt een ⚠️, het laagste haalbare doel een 🎯.

## 5.25.0
- **Zelflerend netladen:** elke nacht na middernacht kijkt Kwartiermeester of het netladen van de vorige nacht genoeg was. Was de batterij leeg terwijl het duur was en kwam je stroom van het net, dan laadt hij voortaan meer (tot 150 % van het berekende verbruik). Bleef er om middernacht nog veel over, dan wat minder (tot 80 %). Elke bijstelling staat in het logboek; de huidige stand zie je bij Instellingen → Batterij.

## 5.24.0
- **Beter weten wat je huis verbruikt:** Kwartiermeester leert je verbruik per uur nu apart voor **werkdagen** en voor **weekend en feestdagen** (Belgische feestdagen, ook Pasen, Hemelvaart en Pinksteren), over de laatste 6 weken. Is er een buitentemperatuur ingesteld, dan leert hij ook hoeveel meer je verbruikt als het kouder is (of warmer, met airco's) en rekent hij met de weervoorspelling (bij een weather-entiteit) of met de temperatuur van nu. Dat maakt netladen, sparen en de verwachting juister. Je ziet het bij Instellingen → Batterij.

## 5.23.1
- Grafiek Stroomprijzen: de groene staafjes ("auto mag laden") verschijnen alleen nog als de laadpaal op **Slim** staat. In Snel, Zon of Uit zeiden ze niets en waren ze verwarrend.

## 5.23.0
- **Tik op de grafiek:** in de grafiek Stroomprijzen en in de batterijverwachting toon je met één tik (of met de muis) het kwartier en de prijs, plus wat er dan gebeurt (batterij laadt, auto laadt). Met je vinger opzij schuiven loopt door de kwartieren; elders tikken sluit het.

## 5.22.0
- **Huawei batterijcontrole herkennen:** voert de omvormer een batterijcontrole (SOH-kalibratie) uit – een volledige laad- en ontlaadbeurt – dan ziet Kwartiermeester dat aan de sensor *SOH calibration status* van de Huawei Solar-integratie (of rechtstreeks via Modbus). Hij geeft de batterij dan vrij en stuurt ze niet tot de controle klaar is, toont een uitleg op het dashboard en stuurt een melding bij het begin en het einde. Staat de controle "in afwachting", dan zie je dat ook.

## 5.21.0
- **Widget op je gsm:** nieuwe sensoren in Home Assistant (apparaat Kwartiermeester, via MQTT) die passen in een widget van de Home Assistant-app: *Samenvatting* (bv. "⚡ 1,2/2,5 kW · 🔋 54 % · 🚗 65 % · € 0,29"), *Kwartier tot nu*, *Kwartier t.o.v. doel* (%), *Thuisbatterij*, *Auto batterij* en *Groen op het net*. Hoe je de widget toevoegt staat bij Instellingen → App en pincode.

## 5.20.0
- **🌱 Groen laden** (Laadpaal → Slim laden): Kwartiermeester haalt elk uur de voorspelling op van het aandeel zon en wind op het Belgische net (energy-charts.info) en kiest voor je laadplan liever de groene kwartieren. Je bepaalt zelf hoeveel groen meer mag kosten (standaard 5 cent per kWh bij 100 % hernieuwbaar). Je ziet ook hoe groen het net nu is en wanneer het vandaag het groenst wordt.

## 5.19.0
- **Maandrapport laden voor je werkgever** (tabblad Laadpaal → Laadsessies): kies maand en wagen en open een afdrukbaar rapport (bewaren als PDF) met elke laadsessie, de geladen kWh, het zonnedeel, de werkelijke kost van het net en de vergoeding. Standaard aan het **CREG-tarief** van je gewest (het maximale vaste bedrag per kWh dat de fiscus aanvaardt voor thuisladen van een bedrijfswagen; ingebouwd van Q4 2025 t.e.m. Q4 2026), of aan je eigen tarief.

## 5.18.0
- **Contract vergelijken** (tabblad Verbruik): vul de all-in prijzen van andere contracten in (dag, nacht, injectie, vaste vergoeding – zoals in de V-test van de VREG). Kwartiermeester rekent met je eigen verbruik per kwartier uit wat je over de laatste 30 dagen, 90 dagen of een jaar betaald zou hebben, en per jaar het verschil met je huidige contract. Je ziet ook je gemiddeld betaalde prijs tegenover de gemiddelde dynamische prijs.

## 5.17.0
- **Zonnevoorspelling per uur bijgesteld:** Kwartiermeester bewaart elke avond de voorspelling per uur voor morgen en vergelijkt die met wat je panelen op elk uur echt opbrachten. Zo leert hij bv. dat een boom 's ochtends schaduw geeft, of dat je panelen 's avonds meer opbrengen dan voorspeld. Na 5 dagen met een detailvoorspelling (Solcast of Forecast.Solar) rekent hij per uur bij; tot dan met één factor voor de hele dag. Je ziet de factoren bij Instellingen → Zon.

## 5.16.0
- **Verwachting komende uren** (tabblad Batterij): een grafiek van hoe je batterij-% de komende 36 uur verloopt volgens het plan van Kwartiermeester – met je verbruiksprofiel, de zonnevoorspelling, de prijzen en de momenten van netladen. Eronder: de verwachte kosten, hoeveel kWh van het net, wanneer de batterij het laagst staat, en hoeveel duurder het zou zijn zonder netladen en sparen (wat er op het einde nog in de batterij zit telt mee).

## 5.15.2
- **"Toch laden in dit venster"** geldt nu precies voor dat venster (bv. 12:15–12:45): vóór het venster blijft je maximumprijs gelden, er wordt dus niet meteen geladen. Het dashboard toont na de knop wanneer hij zal laden, en onder de knop staat hoe je het altijd automatisch laat gebeuren.

## 5.15.1
- Het voorstel "Laden loont, maar ligt boven je maximumprijs" was in donkere modus onleesbaar (lichte tekst op een lichtgele achtergrond). Nu leesbaar in licht en donker.
- De uitleg bij netladen verwijst naar het voorstel in plaats van "de prijzen liggen te dicht bij elkaar".

## 5.15.0
- **Dure dagen: laden boven je maximumprijs als het loont.** Liggen alle prijzen boven je maximumprijs, maar is goedkoop laden voor de dure uren toch voordelig (genoeg verschil, slijtage meegerekend), dan krijg je ruim op voorhand een melding en een voorstel op het dashboard: wanneer, aan welke prijs, hoeveel kWh en hoeveel goedkoper. Met **"Toch laden in dit venster"** sta je het eenmalig toe; daarna geldt je maximumprijs weer.
- Nieuwe instelling bij Batterij → **Op dure dagen**: *Melden en vragen* (standaard), *Gewoon laden als het loont* of *Nooit boven de maximumprijs*.

## 5.14.1
- "Delen met de maker" is verborgen in de instellingen zolang er geen server van de maker ingesteld is.

## 5.14.0
- **Delen met de maker (opt-in):** nieuw onderdeel in Instellingen. Je kiest apart of je je gebruik (anoniem), je foutmeldingen (anoniem, opgeschoond) en meekijken (alleen bekijken) deelt. Alles staat standaard uit, uitzetten wist de gegevens ook op de server, en je ziet letterlijk wat er verstuurd wordt. Werkt pas als de maker zijn server heeft ingesteld.
- Nieuw in de repository: **Kwartiermeester Centrale** (map `centrale/`), de server die dit ontvangt en een overzicht toont van alle installaties, fouten en meekijken.

## 5.13.0
- **Tabbladen aan/uit:** bij Instellingen → App en pincode → Tabbladen zet je tabbladen uit die je niet nodig hebt, bijvoorbeeld Laadpaal als je geen laadpaal hebt. De bijhorende tegel op het overzicht verdwijnt mee. Dit geldt voor iedereen die deze Kwartiermeester opent; de instellingen blijven bereikbaar en Kwartiermeester blijft op de achtergrond alles doen.

## 5.12.2
- **Laadpaal zonder auto:** in Snel (of Slim) toonde de laadpaalkaart "Laadt met 6.063 W (25 A)" terwijl er geen auto hing. Dat was de ingestelde laadstroom, geen echt verbruik. Nu staat er "Geen auto verbonden – laadpaal staat klaar op 25 A", met de status van de laadpaal (bv. Available).
- Is er een sensor voor het laadvermogen gekozen maar is die niet leesbaar, dan schat Kwartiermeester niet meer uit de laadstroom (dat gaf 9.200 W in het stroomschema). De kaart toont welke sensor niet leesbaar is.
- Alfen: de toestanden Booting, Check Mains, Suspended EV Disconnected en In Operative tellen als "geen auto".

## 5.12.1
- **Auto in "Energie op dit moment":** als de laadpaal meldt dat er geen auto verbonden is, telt het laadvermogen als 0 W. Meldt de laadpaal meer dan het huis in totaal verbruikt (zon + net − batterij), dan klopt de sensor niet: het vermogen wordt dan begrensd en er komt één keer per uur een melding in het logboek met de sensor die fout is.

## 5.12.0
- **Doorgeefluik voor de Huawei Solar-integratie:** de wifi van een Huawei-omvormer aanvaardt maar één verbinding. Kwartiermeester houdt die nu zelf en geeft de vragen van de integratie in Home Assistant door. Zet in de integratie als host de add-on (zie Installatiecontrole), poort 502. Alles van de integratie blijft werken.
- **Inloggen op de omvormer:** met het installateurswachtwoord in de opties kan Kwartiermeester ook via de wifi van de omvormer sturen. Logt de integratie al in via het doorgeefluik, dan is dat niet nodig.
- Unit-id 0 (wifi van de omvormer) werd bij het starten op 1 gezet.

## 5.11.0
- **Huawei rechtstreeks via Modbus TCP:** Kwartiermeester kan de omvormer, LUNA2000-batterij en netmeter nu zelf uitlezen en sturen (netladen, ontladen blokkeren, gedwongen laden/ontladen, teruglevering beperken), zonder de Huawei Solar-integratie. Vul bij de add-on-opties het IP-adres van je SDongle in. Eerste stap naar een Kwartiermeester die ook zonder Home Assistant werkt.
- Zonder Home Assistant (geen token, wel een Huawei-adres) start Kwartiermeester nu ook. Het stuurt dan geen sensoren naar HA.
- De lokale Huawei-batterij wordt bij automatisch zoeken niet meer als auto herkend.

## 5.10.4
- **Energie op dit moment:** toestellen met een meter tonen onder 30 W hun echte vermogen (bv. "0 W" of "4 W") in plaats van "uit". Een stopcontact dat aan staat maar niets verbruikt, stond vroeger als "uit". De bewegende lijn verschijnt nog altijd pas vanaf 30 W.

## 5.10.3
- Bij het opstarten stuurt Kwartiermeester alleen nog een stop naar de batterij als er vóór de herstart echt een laad- of verkoopopdracht liep. Een stop zonder lopende opdracht kan sommige Huawei-batterijen in *Standby* zetten. Een opdracht die toch bleef hangen, vervalt sowieso na 30 minuten.

## 5.10.2
- **Batterij levert weer als ze mag:** Kwartiermeester leest elke minuut het maximale ontlaadvermogen op de omvormer na. Stond dat nog op 0 W terwijl ontladen mocht, door een herstart, een mislukte opdracht, testmodus of een wijziging in FusionSolar, dan zet hij het recht en zet hij het in het logboek. Vroeger bleef de batterij dan stilstaan en kwam alles van het net.
- **Testmodus uit:** de omvormer wordt eerst in een gekende toestand gezet. Wat in testmodus "zou" gebeuren, telde vroeger al als gedaan, waardoor een blokkering of netladen na testmodus soms niet echt verstuurd werd.
- **Logboek:** "Back-up bewaard" stond bij Piek (door het woord "kwartiermeester"), en wijzigingen aan testmodus stonden bij Test. Beide staan nu juist.

## 5.10.1
- **Netladen rekent met wat er bij het laden nog in de batterij zit.** Tot het laadmoment (bv. 03:00) levert de batterij nog aan je huis. Vroeger telde Kwartiermeester toch het niveau van nu mee (bv. 18 %) en laadde hij daardoor te weinig bij voor de dure uren van de volgende dag. Bij gelijke prijs laadt hij liever later, dichter bij de dure uren.
- **Gsm:** de pagina wordt nooit meer breder dan het scherm (lange namen en keuzelijsten), en iPhone zoomt niet meer vanzelf in als je op een invoerveld tikt.

## 5.10.0
- **Batterij laden van het net: Uit / Automatisch / Nu laden** (onder "Huis gebruikt" en op het tabblad Batterij):
  - **Uit:** de batterij laadt alleen met zon
  - **Automatisch:** laadt in de goedkope uren, volgens je instellingen bij Batterij
  - **Nu laden:** laadt meteen van het net, ongeacht de prijs, tot je *Laden tot*. Je kwartierpiek blijft beschermd. Is het doel bereikt, dan gaat hij terug naar Automatisch. Ook als schakelaar *Batterij nu laden van het net* in Home Assistant.
- **Logboek als eigen tabblad:** alle gebeurtenissen van de laatste **90 dagen**, ook over een herstart heen, per dag. Je kunt filteren op batterij, airco, laadpaal, piek, instellingen en test, en zoeken. Het tabblad ververst elke 15 s. Vroeger bleven alleen de laatste 60 bewaard, en die waren na een herstart weg.

## 5.9.4
- **Netladen aan/uit naast "Huis gebruikt":** in "Energie op dit moment" en op het tabblad Batterij zet je *Batterij laden van het net* met één schakelaar aan of uit. Eronder staat wanneer hij de volgende keer laadt en hoeveel. Het is dezelfde instelling als bij Instellingen → Batterij, en als schakelaar in Home Assistant.

## 5.9.3
- **Schattingen los van "Rest van huis":** een airco zonder meter staat in het stroomschema met de waarde die je ingaf (bv. ± 1.000 W). *Rest van huis* blijft het echte verbruik min de toestellen met een meter. Het verkleinen van schattingen uit 5.9.2 is weg.

## 5.9.2
- **Geschat verbruik nooit hoger dan het echte:** gebruikt je huis minder dan de som van de schattingen (bv. 628 W tegenover een airco die op ± 1.000 W geschat is), dan maakt het stroomschema de schattingen evenredig kleiner zodat ze passen.

## 5.9.1
- **Airco's in een eigen tabblad.** Het tabblad verschijnt zodra je een airco toevoegt.
- **Energie op dit moment:** elke airco die aan staat, heeft een eigen bolletje met ❄️. Airco's die uit staan, worden niet getoond. Er passen nu 5 toestellen apart in het schema voor de rest samen gaat, en lange namen passen beter.
- **Swingen niet meer dubbel:** geeft de airco zelf al swingstanden (zoals bij Panasonic), dan verdwijnen de dubbele keuzelijsten.

## 5.9.0
- **Kies zelf: net of batterij.** Met de schakelaar *Huis gebruikt* (in "Energie op dit moment" en op het tabblad Batterij, ook als keuzelijst in Home Assistant):
  - **Automatisch:** zoals vroeger, Kwartiermeester beslist (sparen voor dure uren, minimumniveau…)
  - **Net:** de batterij levert niet en je huis draait op het net. Dreigt je kwartierpiek, dan helpt de batterij toch.
  - **Batterij:** de batterij levert altijd zolang ze kan, ook als sparen voor later voordeliger zou zijn
  - Netladen en verkopen werken los daarvan zoals ingesteld.

## 5.8.1
- **Airco's: verticaal en horizontaal swingen** instellen op de kaart *Airco's* (↕ en ↔). Kwartiermeester neemt de standen over van de airco in Home Assistant. Zet je integratie het swingen in aparte keuzelijsten van hetzelfde toestel, zoals Panasonic Comfort Cloud, dan vindt hij die vanzelf.

## 5.8.0
- **Airco's bedienen** (Overzicht → kaart *Airco's*): per airco de temperatuur (− / +), de modus (verwarmen, koelen, drogen…), de ventilator, en de binnentemperatuur. Werkt met elke airco die als climate-entiteit in Home Assistant zit, bv. via Panasonic Comfort Cloud. Voeg ze toe bij *Verbruikers → Alleen meten → + Airco zonder meter*.
- **Airco's slim sturen** (per airco aan of uit te zetten):
  - **dreigt je kwartierpiek**, dan zet Kwartiermeester de temperatuur even zachter, standaard 2 °C (verwarmen lager, koelen hoger)
  - **bij zon-overschot of een negatieve prijs** wat extra voorverwarmen of voorkoelen, standaard 1 °C
  - zet een airco **nooit aan of uit**, en verschuift alleen tijdelijk ten opzichte van jouw eigen temperatuur
  - verander je zelf de temperatuur, dan wordt dat de nieuwe basis. Hij past hoogstens om de 5 minuten aan, behalve bij een dreigende piek.
  - in testmodus, bij *Beheer uit* en bij het stoppen van de add-on gaan de airco's terug naar jouw instelling

## 5.7.1
- **Grafieken werken weer.** Sinds 5.6.3 bleven de prijsgrafiek, de kwartierwaarden en de andere grafieken leeg, door een fout in de code van de assen.

## 5.7.0
- **Airco's (en andere toestellen) zonder meter tonen:** bij *Verbruikers → Alleen meten* kies je met **+ Airco zonder meter** je airco uit Home Assistant (climate) en geef je een geschat vermogen in. Verwarmt of koelt hij, dan verschijnt hij in "Energie op dit moment" als "± 500 W". Staat hij aan maar wacht hij (hvac_action idle), dan telt hij voor 15 %. Uit is 0 W. Het geschatte vermogen gaat af van "Rest van huis". Kies je later een vermogensensor, dan krijgt die voorrang. Het sturen verandert niet: de kwartierpiek en het netladen werken altijd met wat de netmeter meet.

## 5.6.5
- **Netladen kijkt 24 uur vooruit** in plaats van 12 uur. Vanuit de nacht ziet hij nu ook de avondpiek van de volgende dag. Zo herkent *Slim* goedkope nachtkwartieren beter als ze lonen.

## 5.6.4
- **Netladen: duidelijke uitleg.** Met *Slim* laadt de batterij sinds 5.6.1 alleen wat je huis in de dure uren nodig heeft. De uitleg toonde toch nog "Laadt dan tot 92 %", ook als er maar één kwartier gepland was. Nu staat er hoeveel hij laadt en tot welk niveau, bv. "± 0,6 kWh, tot ± 22 %". Dat geldt ook voor de batterijkaart, de planning en de melding.

## 5.6.3
- **Alles in W:** vermogens staan overal in watt (bv. 3.400 W in plaats van 3,4 kW): op het dashboard, in de grafieken, op de gezinsweergave en in de meldingen. Energie blijft in kWh, en het capaciteitstarief blijft in € per kW per jaar, zoals op je factuur.
- **Energie op dit moment:** laadt de batterij van het net, dan toont het rechterpaneel dat nu apart ("Batterij laden van het net") met het totaal van het net eronder. Vroeger stond daar alleen het huisverbruik (bv. 400 W), terwijl je 3.400 W van het net haalde.

## 5.6.2
- **App op je gsm:** de kolom met de pincode schoof uit de kaart door de lange link van de gezinsweergave. Lange links breken nu af.
- **Gezinsweergave:** de link gebruikt nu de eigen poort (bv. `http://192.168.0.224:8096/gezin`) in plaats van de ingress-link van Home Assistant. Die bevat een tijdelijke sleutel en werkte later of op een ander toestel niet meer.

## 5.6.1
- **Batterij kan niet meer blijven doorladen:** netladen en verkopen gebruiken nu een opdracht met een duur van 30 minuten, die Kwartiermeester elke 10 minuten vernieuwt. Valt Kwartiermeester weg (crash, herstart, mislukte stop), dan stopt de omvormer vanzelf binnen het half uur. Vroeger liep de opdracht door tot het doel van 90 %.
- **Een mislukte stop wordt opnieuw geprobeerd** (elke minuut) in plaats van vergeten. Netladen telt pas als gestopt als de omvormer de stop aanvaardt.
- **Testmodus laat niets meer achter:** bij het aanzetten geeft Kwartiermeester eerst de batterij vrij, en stoppen en limieten terugzetten gaan ook in testmodus altijd door.
- **Bij het opstarten** wordt een oude laad- of ontlaadopdracht op de omvormer eerst gestopt.
- **Bij het stoppen van de add-on** komt de batterij als eerste aan bod, en de add-on krijgt 30 s in plaats van 10 s.
- Verkopen aan het net wordt bewaard over een herstart heen. Netladen en verkopen lopen nooit meer tegelijk.
- **Netladen rekent zuiniger:** de batterij laadt alleen nog wat je huis echt verbruikt in de dure kwartieren, min wat er al in zit, in plaats van altijd tot het doel. Ook de grens van de omvormer voor laden van het net (bv. 3 kW) telt mee. Het logboek toont waarom hij laadt.
- **Pincode veiliger:** de cookie gebruikt nu een geheim dat alleen op jouw installatie bestaat, en na 10 foute pogingen wacht de login een kwartier. Je moet één keer opnieuw je pincode ingeven.
- **Bescherming tegen andere websites:** verzoeken die van een andere website komen, worden geweigerd.
- **Fluvius-import:** het uur dat bij de overgang naar wintertijd twee keer voorkomt, wordt niet meer opgeteld (dat gaf een te hoge waarde). Grote bestanden worden in de browser eerst kleiner gemaakt, en bij een fout zie je de echte reden.
- Wijzigingen aan belangrijke schakelaars via het dashboard staan nu in het logboek. Kleinere oplossingen: geen `nan` meer in instellingen via MQTT, en een stabielere MQTT-verbinding.

## 5.6.0
- **Gas en buitentemperatuur** (tab Verbruik):
  - je gasverbruik per dag uitgezet tegen de buitentemperatuur
  - verbruik per graaddag, en hoeveel gas je zonder verwarming nodig hebt (warm water en koken)
  - per maand de vergelijking tussen wat je stookte en wat normaal is bij dat weer
  - kies je buitentemperatuur (sensor of weerbericht) bij Instellingen → Meters; Kwartiermeester vult de laatste 60 dagen aan uit Home Assistant
- **Gezinsweergave** ("Stroom nu"): een eenvoudige pagina voor de rest van het gezin. Ze toont of het nu een goed moment is om grote toestellen aan te zetten, hoeveel er nog bij kan, het beste moment in de komende uren, de prijs per uur, de zon, de batterij en de auto. Je opent ze via Instellingen → App en pincode en kunt ze op het beginscherm zetten.

## 5.5.0
- **Verbruiksprofiel per uur:** het sparen van de batterij rekent met je eigen verbruik per uur van de dag (mediaan van de laatste 4 weken, zonder de auto), niet meer met één daggemiddelde. Het profiel staat bij Batterij → Sparen.
- **Zonnevoorspelling bijstellen:** elke dag wordt de voorspelling vergeleken met wat je panelen echt opbrachten. Na 5 dagen rekent Kwartiermeester met die verhouding (tussen 50 en 150 %). Dat geldt voor het netladen en voor het sparen. Uitzetten kan bij Batterij → Zonnevoorspelling.
- **Prijsalarm:** een melding als de stroom onder je eigen grens zakt (Instellingen → Meldingen).
- **Weekrapport:** maandagochtend je piek, je kosten en de besparing van de week ervoor, met een vergelijking met de week daarvoor.
- **Automatische back-up:** elke week in share/kwartiermeester, waar Home Assistant hem in zijn eigen back-ups opneemt. De laatste 8 blijven bewaard.
- **Zelfcontrole:** elke 1e van de maand worden sensoren, tellers, gemeten kwartieren, batterijrendement, batterijcapaciteit en zonnevoorspelling nagekeken. Je krijgt alleen een melding als er iets mis is. Bij Controle kan het ook meteen.
- **Kant-en-klaar dashboard voor Home Assistant** (Instellingen → Home Assistant): kopiëren en plakken in de Raw-configuratie-editor.
- Kwartiermeester houdt per kwartier ook het verbruik van de laadpaal bij.

## 5.4.0
- Nieuw tabblad **Analyse**:
  - **Wat zou je elders betalen?** Je eigen kwartierverbruik doorgerekend met de formules van ENGIE, TotalEnergies, Eneco en Ecopower. Je kunt ze aanpassen bij Instellingen → Prijzen.
  - **Wat als…** Wat je had betaald zonder batterij, met je batterij als enkel eigen zonnestroom, of met 5 of 10 kWh extra. Het capaciteitstarief telt mee.
  - **Controle met Fluvius:** lees de kwartiertotalen uit Mijn Fluvius in (CSV). Je ziet per maand de piek van Fluvius naast die van Kwartiermeester.
- **Batterijgezondheid** (tab Batterij): rendement, laadcycli per maand en een schatting van de werkelijke capaciteit.
- **Prijzen van morgen:** elke middag een melding met de goedkoopste 2 uur en het duurste uur van morgen.
- **Vakantiemodus** (Instellingen → Controle, ook als schakelaar in Home Assistant):
  - geen grootverbruikers meer
  - geen tips over de wasmachine
  - enkel meldingen over problemen
  - kan vanzelf stoppen op een gekozen datum
- **Melding bij een nieuwe versie**, met wat er verandert. Bovenaan verschijnt ook een knop "Versie x".
- Kwartiermeester bewaart nu per kwartier hoeveel kWh er van en naar het net, de zon en de batterij ging, met de EPEX-prijs. Met energietellers vult hij de laatste 10 dagen aan uit Home Assistant. Dat zit ook in de back-up.

## 5.3.4
- "Batterij levert tot" is nu een echte ondergrens: zakt de batterij tot dat niveau, dan houdt Kwartiermeester de rest achter. Alleen bij een dreigende kwartierpiek levert ze nog. Ze komt pas vrij als ze 2 % hoger staat. Zet op 0 om uit te schakelen.
- Netmeting: een afname-sensor die lang niets meldt (bv. Niko die alleen bij een verandering meldt, terwijl de afname 0 W blijft) telt niet meer als bevroren zolang de netmeter hetzelfde zegt. Dat gaf onterechte meldingen "Netmeting via reserve".
- De spaarstand van de batterij blijft bewaard over een herstart van de add-on.

## 5.3.3
- Batterij sparen kijkt verder vooruit: als er geen laadbeurt van het net gepland is, bekijkt het alle bekende prijzen (tot 48 u) in plaats van 24 u. Is morgenavond duurder dan vanavond, dan spaart de batterij daarvoor.
- De verwachte zon tot dan (ook van morgen) telt mee als extra energie in de batterij.
- De uitleg zegt "tot morgen 17:45" als het sparen tot de volgende dag loopt.

## 5.3.2
- Batterij sparen houdt nu vol: eenmaal aan het sparen blijft de batterij dicht tot het eerste dure kwartier, ook als de prijs intussen wat stijgt. Voorheen liet ze los zodra de prijs boven de 20 %-marge kwam, waardoor de batterij toch leegliep.
- De uitleg zegt nu tot hoe laat de batterij spaart.

## 5.3.1
- Planning onder de prijsgrafiek: duidelijkere namen ("Batterij laadt van net", "Batterij voor dure uren") en leesbare labels boven de balkjes.

## 5.3.0
- "Alleen meten": toestellen (bv. een Shelly-stekker) die je in het stroomschema en bij Verbruikers wil zien, zonder sturen of meldingen.

## 5.2.2
- Energie op dit moment: een toestel dat zowel bij "Toestellen die je zelf start" als bij de grootverbruikers staat, verschijnt nog maar één keer.

## 5.2.1
- Energie op dit moment: tot vier toestellen apart; de rest staat er met hun namen in plaats van "Andere toestellen".

## 5.2.0
- Energietellers: verbruik, afname, teruglevering, zon en batterij komen uit de kWh-tellers van je meters (HomeWizard, Huawei). Klopt tot op de kWh, ook als de add-on even stillag.
- Bij het koppelen worden de afgelopen dagen (standaard 30) uit de geschiedenis van Home Assistant aangevuld.

## 5.1.2
- Opgelost: de add-on startte niet als een entiteit in Home Assistant een ongewone eenheid had.
- Een fout bij het zoeken van entiteiten houdt het opstarten niet meer tegen.

## 5.1.1
- Instellingen passen weer netjes op de gsm (de Prijzen-pagina was te breed).

## 5.1.0
- Energiecontracten: per contract leverancier, start- en einddatum, prijsformule, vaste vergoeding, injectie en gasprijs.
- Overstappen: voeg het nieuwe contract toe met de startdatum; vanaf die dag rekent Kwartiermeester met de nieuwe prijzen. Alle gegevens blijven bewaard.
- Kosten per contract, en het contract per maand in het overzicht.
- Herinnering als je contract binnen 30 dagen afloopt.
- De vaste vergoeding telt mee in de netto stroomkost.

## 5.0.1
- Gasprijs staat nu bij Instellingen → Prijzen.

## 5.0.0
**Veiligheid**
- Testmodus: Kwartiermeester stuurt niets, maar toont wat hij zou doen.
- Veilige stroom van de laadpaal (Alfen "Safe current") wordt zelf ingesteld.
- Noodrem-automatisering in Home Assistant: valt Kwartiermeester weg, dan gaat de laadpaal naar de minimumstroom.
- Bij het stoppen van de add-on gaat de laadpaal naar de minimumstroom.
- Bevroren of afwijkende netsensor wordt herkend; dan neemt de netmeter het over.

**Geld**
- Injectietarief (dynamisch of vast), netto stroomkost.
- Kost van het capaciteitstarief per maand.
- Vergelijking met een vast contract.
- Slijtage van de batterij wordt meegerekend.
- Batterij verkoopt aan het net bij een hoge injectieprijs (optioneel).

**Auto's**
- Laadsessies per wagen, met kost en zon – ook als CSV voor Excel.
- Laaddoel in de Smart gelijkzetten en voorverwarmen voor vertrek.
- Laadplan rekent op de verwachte zon tot het vertrek.
- Echt verbruik (kWh/100 km) gemeten uit kilometerstand en batterij.

**Huis en inzicht**
- Zonnevoorspelling per kwartier (Solcast en vergelijkbare integraties).
- Grootverbruikers: "goedkoopste uren per dag" voor boiler of warmtepomp.
- Wanneer ontstaan je pieken: hoogste kwartier per uur van de dag.
- CO₂ van je netstroom (met de Electricity Maps-integratie).
- Injectieprijs als sensor voor het Energie-dashboard.
- Meldingen per persoon: per gsm kiezen welke onderwerpen en welke wagen.
- Back-up bevat nu ook de hele geschiedenis.

## 4.6.1
- Vertrektijden onder Laadpaal → Mijn wagens, om open te klappen.

## 4.6.0
- Instellingen achter het tandwiel, wagens met keuzelijst, batterij in % en km.
