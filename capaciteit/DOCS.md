# Kwartiermeester – Slim laden & piekbeheer

Stuurt je laadpaal, je Huawei-batterij en andere grootverbruikers slim op basis van zonne-overschot en EPEX-prijzen, zonder dat je kwartierpiek (capaciteitstarief) boven je doel gaat. Open het dashboard via **Kwartiermeester** in de zijbalk.

## Eerste keer

Bij de eerste start zoekt Kwartiermeester zelf je laadpaal, wagens, prijssensor en zonnevoorspelling in Home Assistant en vult hij lege velden in. Klopt er iets niet, kies dan zelf de juiste entiteit of klik op **Instellingen → Automatisch zoeken**.

1. **Instellingen**: kijk de installatiecontrole na en vul de prijsformule van je contract in.
2. **Laadpaal → Koppeling**: kies minstens de laadstroom. Optioneel: aan/uit, laadvermogen, auto verbonden, batterijpercentage van de auto en fasenwissel.
3. **Batterij**: zet goedkoop netladen aan en koppel eventueel je zonnevoorspelling (Forecast.Solar of Solcast).
4. **Verbruikers**: voeg toestellen met een slimme schakelaar toe (boiler, warmtepomp, airco…).

Gebruik je evcc nog? Zet evcc dan uit, anders sturen twee systemen dezelfde laadpaal en batterij.

## Huawei rechtstreeks (zonder Huawei Solar-integratie)

Kwartiermeester kan je Huawei-omvormer, LUNA2000-batterij en de netmeter (DTSU666) zelf uitlezen en sturen via Modbus TCP. Je hebt dan de Huawei Solar-integratie niet meer nodig. Dit is de eerste stap om Kwartiermeester ook zonder Home Assistant te laten draaien.

1. Zet Modbus TCP aan op je SDongle (staat het al aan voor de Huawei Solar-integratie, dan is dit al in orde). In de FusionSolar-app, als installateur: inbedrijfstelling van de SDongle → communicatie-instellingen → Modbus TCP → **Inschakelen (onbeperkt)**.
2. Vul bij de add-on-opties **Huawei rechtstreeks: IP-adres** in (het IP van je SDongle). Poort 502 en unit-id 1 kloppen voor een SDongle; rechtstreeks via de wifi van de omvormer is het poort 6607 en unit-id 0.
3. Laat de velden Netmeter, Batterij, … leeg: Kwartiermeester vult ze zelf in met de lokale meters (`sensor.huawei_lokaal_…`).

Controleer daarna in **Instellingen → Installatiecontrole** of "Huawei rechtstreeks (Modbus TCP)" groen staat.

### Huawei Solar-integratie behouden (doorgeefluik)

De wifi van de omvormer aanvaardt maar één verbinding tegelijk. Kwartiermeester houdt die ene verbinding en speelt de vragen van de Huawei Solar-integratie door (het doorgeefluik, standaard op poort 502). Zo blijven alle sensoren en knoppen van de integratie in Home Assistant werken.

1. Vul bij de add-on-opties in: **IP-adres** van de omvormer (meestal 192.168.200.1), **poort** 6607 en **unit-id** 0. Herstart de add-on.
2. In Home Assistant: **Instellingen → Apparaten en diensten → Huawei Solar → ⋮ → Opnieuw configureren**. Zet als host de naam die Kwartiermeester toont bij **Installatiecontrole → Doorgeefluik** (bv. `a1b2c3d4-capaciteit`), poort 502 en dezelfde unit-id (0) als voorheen.
3. Logt de integratie in met je installateurswachtwoord, dan gaat dat via het doorgeefluik, en mag Kwartiermeester meteen ook sturen. Wil je dat Kwartiermeester ook zonder de integratie kan sturen, vul dan bij de opties ook het **Huawei-wachtwoord** in.

Wordt de verbinding met de omvormer vernieuwd, dan sluit Kwartiermeester de verbinding van de integratie. Die verbindt dan vanzelf opnieuw en logt opnieuw in.

Via een SDongle (poort 502) zijn meestal meerdere verbindingen mogelijk; dan heb je het doorgeefluik niet nodig. Zet de poort van het doorgeefluik dan op 0.

## Laadmodi

- **Uit**: niet laden (behalve tot je minimumpercentage).
- **Zon**: alleen zonne-overschot; de thuisbatterij krijgt eerst de zon.
- **Slim**: zon + laden van het net onder je prijsgrens of volgens je laadplan.
- **Snel**: zo snel als je piekbudget toelaat.

## Samen plannen: batterij, auto en airco's

Kwartiermeester maakt één planning voor alles wat goedkope stroom van het net wil. Per kwartier kijkt hij hoeveel
er onder je piekdoel nog vrij is naast het verwachte verbruik van je huis, en verdeelt dat:

1. **De auto** eerst (met een laadplan of vertrekuur), in de goedkoopste kwartieren waar hij past.
2. **De batterij** in wat er overblijft. Kan de auto even goed later laden en is dat samen goedkoper, dan mag zij eerst.
   Laadt de auto op Snel, of op Slim onder je prijsgrens, dan houdt de planning daar ook rekening mee.
3. **De airco's** verwarmen (of koelen) tot 45 minuten extra vlak voor de prijs duidelijk stijgt, als er nog plaats is.
   Alleen airco's die al aan staan en op *Slim* staan, met de graden die je bij zon-overschot instelde.

Je ziet het resultaat op het Overzicht bij **Samen gepland**. Het is een verwachting: in het kwartier zelf blijft de
piekbewaking altijd het laatste woord hebben. Uitzetten kan bij **Instellingen → Batterij → Samen plannen**.

## Wagens en net

Onder **Laadpaal → Wagens** voeg je elke wagen toe met zijn bruikbare batterij, een batterijsensor en eventueel een sensor "kabel aangesloten". Met die laatste herkent Kwartiermeester zelf welke wagen er aan de laadpaal hangt.

Kies onder **Koppeling** ook de soort net: 3×400 V + N (690 W per A op 3 fasen) of 3×230 V zonder neutraal (± 400 W per A), zoals in veel oudere Belgische woningen.

Met een batterijsensor van de auto laad je tot een percentage, met een minimum dat altijd geladen wordt en een maximum dat nooit overschreden wordt. Kan je laadpaal wisselen tussen 1 en 3 fasen, dan kiest Kwartiermeester automatisch: 1 fase bij weinig zon of ruimte (vanaf ± 1,4 kW), 3 fasen als er genoeg is.

## Wat rijden kost

Op het tabblad **Laadpaal** zie je per wagen de kost per 100 km, over de laatste 30 dagen of het laatste jaar:

- **Kost per 100 km:** wat je echt betaalde, met de mix van net en eigen stroom waarmee je laadde.
- **Op netstroom:** alsof je alleen netstroom had geladen, aan de gemiddelde prijs die je er tijdens het laden voor betaalde.
- **Op eigen stroom:** zon en thuisbatterij tellen als gratis. Ernaast staat wat je misliep door die stroom niet terug te leveren.

De berekening gebruikt het verbruik van de wagen (gemeten als je een kilometerstand koos, anders wat je zelf instelde) plus het laadverlies. Dat verlies meet Kwartiermeester uit je laadsessies zodra er 30 kWh met een bekend batterij-% geladen is; tot dan rekent hij met 10 %. Laden onderweg telt niet mee.

## Kosten en meldingen

Kwartiermeester houdt per dag en per maand bij wat je van het net haalt, wat de auto en de batterij kosten en hoeveel je met slim laden bespaart. Elke 1e van de maand om 9 u krijg je een maandrapport.

## Meldingen

Kies onder **Instellingen → Meldingen** je telefoon en welke meldingen je wilt: piek, nieuwe maandpiek, laden gestart/gestopt, auto vol of laadplan klaar, batterij netladen, grootverbruikers, dagoverzicht, maandrapport en problemen. 's Nachts zijn gewone meldingen stil.

### Herinnering om de auto in te steken

Zonder kabel kan Kwartiermeester niet laden. Daarom kijkt hij elke avond (standaard om 20 u, te kiezen bij **Instellingen → Meldingen**) welke wagens binnen de 30 uur vertrekken, volgens hun vertrektijden of het laadplan. Hangt zo'n wagen niet aan de laadpaal en zit hij nog onder zijn laaddoel, dan krijg je één melding. Die komt ook tijdens de stille uren gewoon door.

Is er morgen minstens 8 kWh zon over voor de auto, na je huis en de thuisbatterij, en hangt er geen wagen aan de laadpaal, dan krijg je een tip welke wagen je best aanhangt. Dat kan alleen met een zonnevoorspelling, een batterijsensor van de wagen en de laadpaal op Zon of Slim.

- Hij kijkt naar de sensor *auto verbonden* van je laadpaal en naar *Kabel aangesloten* van elke wagen. Met meer dan één wagen heb je die laatste nodig om te weten wélke wagen er hangt.
- Is dat niet duidelijk, dan probeert hij het tot een uur later en zwijgt hij daarna. Wat hij nu ziet, staat onder de schakelaar.
- Staat de laadpaal op **Uit** of de vakantiemodus aan, dan krijg je geen herinnering.

## Lamp die je verbruik toont

Onder **Instellingen → Lamp** kies je een of meer kleurenlampen die tonen hoeveel stroom je van het net haalt:

- 🟢 je levert al minstens 30 seconden terug aan het net (daarvoor is de lamp wit)
- ⚪ bijna niets van of naar het net (tot 30 W)
- 🔵 tot 2.500 W van het net
- 🟡 van 2.500 tot 4.000 W
- 🔴 meer dan 4.000 W, of fel rood: je kwartierpiek dreigt boven je doel te gaan, dus zet er nu beter geen groot toestel bij

De grenzen en de helderheid (overdag, 's avonds en 's nachts) kan je aanpassen. Met **Groen bij goedkope stroom** wordt de lamp ook groen bij een negatieve prijs of in het goedkoopste kwart van de komende 24 uur, zolang ze anders wit of blauw zou zijn.

Een kleur verandert pas als ze enkele seconden aanhoudt. De lamp verkleurt daarna vloeiend, in 3 seconden; dat pas je aan met **Vloeiend verkleuren** (0 = meteen). Elke 30 seconden kijkt Kwartiermeester na of de lamp de juiste kleur toont, en verbetert ze als dat niet zo is. Zet iets anders de lamp telkens weer anders, dan stopt hij daarmee en zie je dat bij Instellingen → Lamp. Daar staat ook welke lamp Home Assistant niet kan bereiken; komt ze terug, dan krijgt ze binnen enkele seconden weer de juiste kleur. Zet je de lamp zelf uit, dan blijft ze uit tot de kleur of helderheid weer verandert. Helemaal uitzetten kan met de schakelaar bovenaan, of met **Netlamp** in Home Assistant. Tussen 4 en 5 uur 's nachts verandert de lamp niet, en in testmodus stuurt Kwartiermeester ze niet.

Op het **Overzicht** zie je welke kleur de lamp nu heeft en wat die betekent, en of ze uit staat of niet bereikbaar is.

**Kom je van de Node-RED-flow "RGB Netverbruik indicator"?** Zet die flow uit zodra de lamp hier aan staat. Ook de meldingen uit die flow zitten in Kwartiermeester: negatieve prijs en weer normaal, batterij vol met zon, en batterij laadt met zon of van het net.

## Als een meting stilvalt

Kwartiermeester kijkt elke minuut na of je metingen nog lopen: netmeter, batterij, laadpaal, zonnepanelen, wagens, zonnevoorspelling, energietellers, gas en buitentemperatuur. Valt er een stil, dan krijg je één melding (onderwerp **Problemen**) en zie je op het overzicht wat er stilligt, wat dat betekent en wat je kan doen. Werkt de meting weer, dan krijg je dat ook te horen.

- **Geen waarde of verdwenen:** na 15 minuten bij netmeter, batterij en laadpaal, 30 minuten bij de zonnepanelen (alleen overdag), 3 uur bij de energietellers en 6 uur bij de rest. Wagens slapen vaak, dus daar wacht hij ook 6 uur.
- **Wel een waarde, maar ze beweegt niet meer:** bv. het batterij-% verandert niet terwijl de batterij wel laadt of ontlaadt, of het % van de wagen blijft gelijk terwijl de laadpaal laadt.
- **Negeren tot hij weer werkt** verbergt de waarschuwing op het overzicht. Handig als je iets zelf hebt uitgezet.

Slimme stekkers en grootverbruikers staan alleen bij **Instellingen → Controle**, na 24 uur en zonder melding.

## Als je panelen te weinig opbrengen

Elke ochtend vanaf 8 u vergelijkt Kwartiermeester de voorbije zonnige dagen met de zonnevoorspelling (Solcast of Forecast.Solar) en met wat jouw panelen normaal halen. Je hebt daarvoor een zonnevoorspelling en een meting van je zonnepanelen nodig.

- **Vier zonnige dagen na elkaar onder 65 % van normaal, of zes onder 75 %:** melding (onderwerp **Problemen**) en een kader op het overzicht met wat je kan nakijken. Bij bijna geen opbrengst al na twee zonnige dagen.
- **Normaal** is het midden van je vorige vijftien zonnige dagen, dus een voorspelling die altijd wat te hoog zit geeft geen vals alarm. Daar zijn minstens vijf zonnige dagen voor nodig.
- **Tellen niet mee:** grijze dagen, periodes waarin de panelen tussendoor toch eens een volle zonnige dag haalden, en uren waarin de omvormer begrensd was of er geen meting was.
- **Dit is normaal** aanvaardt de lagere opbrengst als nieuwe norm, bv. bij blijvende schaduw.

Eén defect paneel merk je zo niet: dat verschil is te klein. Een volledige rij panelen die uitvalt wel. In de winter zijn er weinig zonnige dagen en duurt het dus langer.

## App op je gsm

- **Home Assistant-app** (aanbevolen): tik in de zijbalk op Kwartiermeester. Werkt ook buiten huis.
- **Eigen app-icoon**: zet in de add-on bij Configuratie → Netwerk een poort (bv. 8096), stel in het dashboard een pincode in en open `http://IP-van-Home-Assistant:poort` op je gsm → "Zet op beginscherm". Werkt alleen thuis of via VPN.

## Wasmachine, droogkast en andere toestellen

Onder **Verbruikers → Toestellen die je zelf start** voeg je toestellen toe die je zelf aanzet. Kwartiermeester toont het goedkoopste startmoment binnen je tijdvenster in de planning en stuurt een melding als het zover is.

## Verbruik en gas

Op **Overzicht** zie je live waar je stroom vandaan komt (zon, batterij, net) en waar ze naartoe gaat. Het tabblad **Verbruik** toont per dag, maand en jaar je verbruik, zonne-opbrengst, afname, teruglevering en gas. Koppel je zonnepanelen en gasmeter (bv. HomeWizard P1) bij **Instellingen → Meters**.

## Toestellen in "Energie op dit moment"

Geef je wasmachine, droogkast of vaatwasser een **vermogensensor** (bv. van een slimme stekker) bij
*Verbruikers → Toestellen die je zelf start*, dan verschijnen ze live in het stroomschema op het
Overzicht. Grootverbruikers met een vermogensensor (bv. een boiler) komen er ook bij. Wat overblijft
heet *Rest van huis*. **Automatisch zoeken** vindt die sensoren meestal zelf.

## Verbruik en kost per toestel

Onderaan het tabblad **Verbruikers** zie je per maand wat elk toestel verbruikte en kostte. Het werkt voor elk toestel met een **vermogensensor**: toestellen die je zelf start, grootverbruikers en *Alleen meten*. Een airco zonder meter telt met het geschatte vermogen dat je invulde en krijgt het label *schatting*.

- **Van het net:** aan je all-in prijs van dat kwartier.
- **Uit de batterij:** wat het laden van die stroom gemiddeld kostte, met 10 % verlies. Zon is gratis, netladen telt aan de prijs van toen.
- **Rechtstreeks van de zon:** gratis.

Elk toestel krijgt dezelfde mix van zon, batterij en net als je hele huis op dat moment. Het capaciteitstarief en vaste vergoedingen zitten er niet in. Ligt Kwartiermeester of de stekker stil, dan telt die tijd niet mee.

## Airco's

Voeg je airco's toe bij **Verbruikers → Alleen meten → + Airco zonder meter**. Kies de airco (climate-entiteit) en een geschat vermogen. Op het Overzicht bedien je ze dan: temperatuur, modus en ventilator. Met **Slim** zet Kwartiermeester de temperatuur even zachter als je kwartierpiek dreigt, en wat hoger (of lager bij koelen) bij zon-overschot. Slim sturen zet ze nooit aan of uit.

**Vergeten uit te zetten?** Zet bij **Instellingen → Verbruikers → Airco's 's nachts uitzetten** de nachtcontrole aan en kies een uur. Elke nacht op dat uur zet Kwartiermeester de airco's uit die nog aan staan, kijkt na of ze echt uit gingen (hoogstens drie pogingen, telkens 5 minuten later) en stuurt je een melding. Een airco die 's nachts aan moet blijven sluit je uit bij **Alleen meten**, met de schakelaar *'s Nachts uitzetten*. De controle gebeurt één keer per nacht: zet je een airco daarna zelf weer aan, dan blijft hij aan. Was Kwartiermeester op dat uur even weg, dan haalt hij de controle tot een uur later in. Staat *Beheer actief* uit, dan gebeurt er niets; in testmodus komt het alleen in het logboek.

## Nieuw in 4.0

### Batterij sparen voor de dure uren
Kwartiermeester rekent uit hoeveel kwartieren je batterij nog kan leveren (niveau, verwachte zon en je
gemiddelde huisverbruik) tot de volgende keer dat ze bijlaadt. Die energie houdt hij voor de duurste
kwartieren. In goedkopere kwartieren zet hij het ontladen op 0 W, zodat je huis dan van het net draait.
Dreigt de kwartierpiek, dan mag de batterij altijd helpen. *Batterij → Sparen voor de dure uren.*

### Negatieve prijzen
Bij een negatieve EPEX-prijs: auto laden (ook in Zon-modus), grootverbruikers aan, batterij ontlaadt niet.
Optioneel laat hij de omvormer niets meer terugleveren (Huawei Solar: `set_zero_power_grid_connection`,
verhoogde rechten nodig; of een eigen number-entiteit). *Instellingen → Negatieve prijzen.*

### Slim maanddoel
Staat er deze maand al een hogere piek, dan stuurt hij tot net onder die piek (tot het maximum dat je
instelt): dat kost niets extra. Volgende maand begint hij weer bij je gewone doel.

### Uitleg bij een nieuwe piek
Komt een kwartier boven je doel uit en is het de hoogste van de maand, dan krijg je te zien wat er toen draaide, wat
je batterij deed en wat genoeg was geweest om eronder te blijven. Toestellen zonder meter staan samen onder *Rest van
het huis*. Geef een toestel een slimme stekker (*Instellingen → Verbruikers*) om het apart te zien. ± = geschat.
*Verbruik → Wat veroorzaakte je pieken?*

### Vertrekschema per wagen
Per wagen en per weekdag een vertrektijd en laaddoel. Staat die wagen aan de laadpaal, dan plant hij de
goedkoopste kwartieren tot dan – ook in Zon-modus. *Laadpaal → Wagens.*

### Home Assistant
Sensoren `sensor.kwartiermeester_*` en `binary_sensor.kwartiermeester_negatieve_prijs` (elke 30 s).
Maak een keuzelijst-helper `input_select.kwartiermeester_laadmodus` met de opties Zon, Slim, Snel en Uit:
Kwartiermeester volgt die in twee richtingen (bv. een Niko-knop via een automatisering).

### Wat Kwartiermeester je opleverde, export en back-up
Tabblad Verbruik toont de besparing per maand en per jaar. *Instellingen → Back-up en export* voor een
back-up van je instellingen en CSV-bestanden voor Excel.

## Kwartiermeester als apparaat in Home Assistant (MQTT)
Installeer de add-on **Mosquitto broker** en voeg de integratie **MQTT** toe. Kwartiermeester vindt de broker
zelf (binnen 10 minuten, of meteen na een herstart) en verschijnt als apparaat **Kwartiermeester** onder MQTT,
met sensoren (prognose, budget, doel, maandpiek, net, prijs, laadpaal, batterij, opgeleverd per maand/jaar,
negatieve prijs, piek dreigt) en bedieningen (laadmodus, beheer actief, doel kwartierpiek, batterij sparen,
goedkoop netladen, slim maanddoel, bescherming negatieve prijzen). Zonder MQTT blijven de losse sensoren werken.

## Indeling (4.6)
Alle instellingen staan nu achter het tandwiel rechtsboven, per onderwerp. De tabbladen tonen alleen wat er
gebeurt. Bij **Laadpaal → Mijn wagens** kies je een wagen en zie je zijn batterij in % én km (bereiksensor van
de wagen, of een schatting met het verbruik in kWh/100 km dat je per wagen instelt).

## 5.0
Zie het tabblad **Wijzigingen** (CHANGELOG) voor alles wat nieuw is: testmodus, noodrem, veilige stroom,
injectietarief, capaciteitskost, laadsessies, voorverwarmen, pieken per uur, meldingen per persoon en meer.

## 5.4: Analyse

- **Leveranciers vergelijken** rekent alleen het energiedeel van de leverancier: EPEX × factor + opslag, zonder btw, plus de vaste vergoeding. Netkosten, heffingen en capaciteitstarief zijn bij elke leverancier gelijk. De formules staan bij Instellingen → Prijzen → Leveranciers vergelijken. Kijk ze na op de tariefkaart, want ze veranderen elke maand.
- **Controle met Fluvius:** download in Mijn Fluvius → Verbruikshistoriek de *kwartiertotalen* als CSV en kies dat bestand bij Analyse.
- **Wat als:** de simulatie gebruikt een eenvoudige batterij die alleen eigen zonnestroom opslaat. Netladen, sparen en piekbeheer zitten er niet in.
- **Updates:** de add-on kijkt elke 6 uur op GitHub of er een nieuwe versie is. Uitzetten kan bij Instellingen → App en pincode.

## 5.5

- **Automatische back-up:** de add-on heeft nu toegang tot de map `share`. Daarom vraagt Home Assistant bij het bijwerken misschien om de add-on opnieuw op te bouwen. De back-ups staan in `share/kwartiermeester`.
- **Dashboard:** het dashboard gebruikt de entiteiten van het MQTT-apparaat Kwartiermeester. Zonder MQTT werkt het niet.

## Factuurcontrole

Tabblad **Analyse → Factuurcontrole**. Vul de periode van je afrekening in en de regels die je wilt nakijken. Lege velden worden overgeslagen.

- **Alleen stroom**, en het totaal vóór aftrek van je voorschotten. Duid aan of de bedragen op je factuur met of zonder btw staan; het totaal is altijd met btw, de vergoeding voor teruglevering is zonder.
- **Verbruik en pieken** komen van je Fluvius-kwartiertotalen als je die ingelezen hebt, anders uit de eigen metingen. Lees ze best eerst in.
- **Prijs per kWh:** elk kwartier × de EPEX-prijs van toen × je contractformule. De vergelijking gebeurt op de kWh van je factuur, zodat een verschil in kWh en een verschil in prijs apart te zien zijn.
- **Afwijking:** meer dan ongeveer 3 % en € 2. Pas je daarna je contract aan bij Instellingen → Prijzen, klik dan opnieuw op **Vergelijken**.
- **Niet te beoordelen** betekent dat er gegevens of tarieven ontbreken. Onder de tabel staat welke.

## Verwachte jaarkost en voorschot

Tabblad **Verbruik → Verwachte jaarkost**. Vul je voorschot per maand in en de eerste dag van je afrekeningsjaar (de dag na de einddatum van je laatste jaarafrekening). Die datum schuift elk jaar vanzelf door. Verandert je voorschot, voeg dan een regel toe met de datum vanaf wanneer het nieuwe bedrag geldt.

- **Voorbije dagen:** zelfde berekening als de factuurcontrole.
- **Komende dagen:** dezelfde weekdag een jaar eerder, bijgesteld met hoe je laatste zes weken afwijken van een jaar geleden, aan de EPEX-prijzen van toen en je huidige contractformule. Dat verschil telt minder mee hoe verder de dag ligt.
- **Capaciteitstarief:** de komende maanden krijgen je gemiddelde maandpiek van de laatste 12 maanden.
- **Gas:** de gemeten m³, en voor de komende maanden de graaddagen van een normaal jaar (KMI, Ukkel). Daarvoor zijn een gasmeter en een buitentemperatuur nodig.
- **Marge:** op wat nog moet komen rekent Kwartiermeester 40 % speling voor stroom, en 15 % voor gas en voor het capaciteitstarief. De marge wordt dus kleiner naarmate het jaar vordert. Ligt je voorschot binnen de helft van die marge, dan heet het "klopt ongeveer".
- **Grote verandering** (nieuwe batterij, auto of warmtepomp): die kent hij pas als ze in je verbruik zit. De schatting past zich dan in de weken erna aan.

## Delen met de maker

In **Instellingen → Delen met de maker** kies je of je iets deelt met de maker van Kwartiermeester. Alles staat standaard uit; elk onderdeel zet je apart aan en weer uit.

- **Gebruik delen (anoniem):** versie en welke onderdelen je gebruikt (laadpaal ja/nee en merk, batterij, aantal airco's, verborgen tabbladen, laadmodus). Geen namen, adressen, IP of verbruik. Elke 6 uur.
- **Foutmeldingen delen (anoniem):** waarschuwingen en fouten van de add-on, opgeschoond: namen van entiteiten, IP-adressen, links en e-mailadressen worden weggelaten.
- **Meekijken toestaan (niet anoniem):** de maker ziet elke minuut een kopie van je dashboard, inclusief de namen van je wagens. Hij kan niets bedienen. Zet dit alleen aan als je hulp vraagt.

Met **Toon wat er verstuurd wordt** zie je letterlijk wat er vertrekt. Alles gaat versleuteld (https) en ondertekend met een sleutel die alleen jouw Kwartiermeester kent. Zet je een onderdeel uit, dan worden die gegevens ook op de server van de maker gewist. Je **installatienummer** staat erbij: geef dat door als je hulp vraagt.

