# Kwartiermeester Centrale

De Centrale ontvangt wat Kwartiermeester-installaties **zelf** willen delen met de maker. Elk onderdeel staat standaard uit en zet de gebruiker apart aan in *Instellingen → Delen met de maker*:

| Onderdeel | Wat | Anoniem |
|---|---|---|
| Gebruik | versie en welke onderdelen gebruikt worden (laadpaal ja/nee + merk, batterij, aantal airco's, verborgen tabbladen, laadmodus) – elke 6 uur | ja |
| Foutmeldingen | waarschuwingen en fouten uit het logboek, opgeschoond (geen entiteiten, IP's, links of e-mails) | ja |
| Meekijken | elke minuut een kopie van het dashboard – alleen bekijken | **nee** |

Zet de gebruiker iets uit, dan wist Kwartiermeester het meteen op de Centrale. Installaties die 180 dagen niets sturen en fouten ouder dan 90 dagen verdwijnen vanzelf.

## Installeren op je NAS of server

1. Kopieer deze repository naar je NAS (of `git clone https://github.com/JaiderJannis/kwartiermeester`).
2. Pas in `centrale/docker-compose.yml` het wachtwoord aan (minstens 12 tekens).
3. Start: `cd centrale && docker compose up -d --build`
   *Synology:* Container Manager → Project → Aanmaken → map `centrale` kiezen.
4. **HTTPS is verplicht.** Kwartiermeester verstuurt alleen naar `https://`-adressen. Kies één:
   - *Synology:* Configuratiescherm → Aanmeldingsportaal → Geavanceerd → Reverse proxy: `https://km.jouwnaam.synology.me` → `http://localhost:8099`, met een Let's Encrypt-certificaat.
   - *Cloudflare Tunnel:* `cloudflared` wijst `https://km.jouwdomein.be` naar `http://localhost:8099` (geen poort openzetten nodig).
   - *Caddy:* `km.jouwdomein.be { reverse_proxy localhost:8099 }`
5. Open het adres, meld aan met je wachtwoord.
6. Zet het adres in Kwartiermeester: `CENTRALE_URL` in `capaciteit/capaciteit.py` en een nieuwe versie uitbrengen. Pas daarna zien gebruikers de keuzes.

## Pagina's

- **/** – alle installaties: versie, laatst gezien, onderdelen, aantal fouten, link om mee te kijken
- **/fouten** – alle fouten (of `?id=` van één installatie), gegroepeerd en geteld
- **/live/‹id›/** – het dashboard van die installatie, alleen bekijken (afgeschermd in een sandbox, link geldig tot middernacht)
- **/export.json** – alle gebruiksgegevens

## Veiligheid

- Elke installatie heeft een willekeurig nummer en een eigen geheime sleutel; elk bericht is ondertekend. Niemand kan zich als een andere installatie voordoen of haar gegevens wissen.
- IP-adressen worden niet bewaard of gelogd.
- De beheerpagina's zitten achter je wachtwoord (8 foute pogingen = 15 minuten wachten).
- Back-up: de map `data/` (`centrale.db`).

## Privacy (AVG/GDPR)

Jij bent verantwoordelijke voor deze gegevens. Kwartiermeester vraagt toestemming per onderdeel en legt in de documentatie uit wat er verstuurd wordt. Bewaar niets langer dan nodig en wis op vraag (de gebruiker kan dat zelf door het onderdeel uit te zetten).
