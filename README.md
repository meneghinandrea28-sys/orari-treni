# Orari dei treni

Orari ufficiali di alcune ferrovie italiane e dei treni che collegano l'Italia ai paesi vicini, raccolti in due file: `network.tsv` per Trenitalia e Trenord, `timetable.tsv` per tutti gli altri.
I file si rinnovano da soli: ogni notte uno script controlla le fonti, scarica quelle cambiate, verifica il risultato e pubblica quelli nuovi.

Non è un servizio delle ferrovie. Gli orari possono contenere errori: prima di partire controlla i canali ufficiali.

## Fonti e licenze

Ogni file è una raccolta di sezioni indipendenti. Ogni sezione viene da una sola fonte e mantiene la licenza di quella fonte, scritta anche nella sua prima riga (`D`).

| Sezione | Fonte | Licenza |
|---|---|---|
| Italo, EAV, Ferrotramviaria, Gargano, FAL, ARST, AMT Genova | [Punto di accesso nazionale, CCISS](https://www.cciss.it/nap/mmtis/public/en/catalog/Dataset) | Nessuna richiesta dalla fonte |
| Trenitalia | [Punto di accesso nazionale, CCISS](https://www.cciss.it/nap/mmtis/public/en/catalog/Dataset) | Nessuna richiesta dalla fonte |
| Trenord | [Regione Lombardia](https://www.dati.lombardia.it/d/3z4k-mxz9) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Trentino Trasporti | [Trentino Trasporti](https://www.trentinotrasporti.it/) | Non indicata |
| Austria | [ÖBB-Personenverkehr AG](https://data.oebb.at/) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Svizzera, Vigezzina-Centovalli, Ferrovia Retica | [opentransportdata.swiss](https://opentransportdata.swiss/) | Uso libero con citazione della fonte |
| Francia, SNCF | [transport.data.gouv.fr](https://transport.data.gouv.fr/datasets/horaires-sncf) | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) |
| Francia, Trenitalia France | [transport.data.gouv.fr](https://transport.data.gouv.fr/datasets/horaires-des-trains-trenitalia-france) | [Licence Ouverte 2.0](https://www.etalab.gouv.fr/licence-ouverte-open-licence/) |
| Slovenia | [DUJPP, nap.si](https://nap.si/), nella copia di [derp-si](https://gitlab.com/derp-si/gtfs-generators) che aggiunge i tratti di confine | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |

**Modifiche rispetto alle fonti:** sono tenuti solo i treni, e dei paesi vicini solo quelli che toccano l'Italia o il confine. Le stazioni uguali sono unite, i nomi uniformati, gli orari di Trenitalia France portati dall'ora UTC a quella italiana. Le parti dello stesso treno divise al confine sono riunite.

## File

- `timetable.tsv` e `network.tsv`: gli orari. Il formato è descritto all'inizio di `build_timetable.py`.
- `stations.tsv`: le stazioni italiane usate per riconoscere quelle delle fonti.
- `update_timetable.py`: scarica, controlla e sostituisce. Se qualcosa non torna, i file restano com'erano.
- `build_timetable.py`: legge i file delle ferrovie e crea i due file.
