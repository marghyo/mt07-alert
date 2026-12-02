# 🏍 MT-07 Alert

Bot gratuito che ogni 15 minuti controlla **Subito.it, AutoScout24, Moto.it, Dueruote, inSella,
Motomercato e i siti dei concessionari** e ti manda su **Telegram** (o ntfy) ogni nuovo annuncio
di Yamaha MT-07 entro 250 km da Paullo, con foto, prezzo, anno, km, località e link.

Gira su **GitHub Actions** (gratis, niente server, niente PC acceso).

---

## Messa online (circa 20-30 minuti)

### 1. Crea il bot Telegram (5 min)
1. Su Telegram apri **@BotFather** → `/newbot` → scegli un nome (es. `MT07 Paullo`) e uno username che finisca con `bot`.
2. BotFather ti dà il **token** (tipo `7712345678:AAH...`). Tienilo da parte.
3. Apri il tuo nuovo bot e premi **Avvia** (o scrivigli `ciao`).
4. Nel browser apri `https://api.telegram.org/bot<TOKEN>/getUpdates` (sostituisci `<TOKEN>`).
   Cerca `"chat":{"id":123456789` → quel numero è il tuo **chat id**.

### 2. Crea il repository GitHub (5 min)
1. Crea un account su github.com (se non ce l'hai) → **New repository** → nome `mt07-alert`.
   - **Public** = minuti di Actions illimitati, controllo ogni 15 min (**consigliato**; nel repo ci sono solo link ad annunci pubblici, il token resta segreto).
   - **Private** = 2.000 minuti/mese gratis. Un giro dura ~2-3 minuti (100 siti), quindi
     cambia il cron in `0 * * * *` (ogni ora) dentro `.github/workflows/alert.yml`.
2. **Add file → Upload files** e trascina **tutto il contenuto** di questa cartella
   (compresa la cartella `.github`; se il browser non la carica, crea il file a mano con
   *Add file → Create new file* e nome `.github/workflows/alert.yml`, poi incolla il contenuto).
3. **Commit changes**.

### 3. Inserisci i segreti (2 min)
*Settings → Secrets and variables → Actions → New repository secret*:

| Nome | Valore |
|---|---|
| `TELEGRAM_BOT_TOKEN` | il token di BotFather |
| `TELEGRAM_CHAT_ID` | il tuo chat id |
| `NTFY_TOPIC` | *(opzionale)* un nome lungo e casuale, es. `mt07-paullo-x7k2q9` |

### 4. Primo avvio e test (5 min)
1. Tab **Actions** → se richiesto, abilita i workflow.
2. Seleziona **MT-07 alert** → **Run workflow** → in *samples* scrivi `3` → **Run**.
3. Entro ~1-2 minuti ricevi su Telegram:
   - un messaggio "✅ nuove fonti attivate" con quanti annunci già online sono stati memorizzati
     (**non** ti vengono notificati tutti, solo da qui in avanti);
   - 3 annunci di esempio marcati 🧪 TEST, per verificare foto e formato.
4. Da questo momento il bot gira da solo ogni 15 minuti.

> Se un passo fallisce: Actions → clicca sull'esecuzione rossa → leggi il log del passo "Controlla annunci".

### 5. Concessionari (già pronti, 5 min di revisione)
Il progetto include già, generati il 01/12/2026 da OpenStreetMap:
- `concessionari.csv` → 723 negozi/concessionari moto in Italia entro 250 km (GitHub lo mostra come tabella),
  con colonna `note` che spiega i casi particolari;
- `dealers.yaml` → 96 pagine "Usato / Occasioni / Pronta consegna" **monitorate automaticamente**
  (anche i siti che caricano gli annunci via JavaScript, se hanno dati strutturati JSON/JSON-LD).
  Fa eccezione chi blocca i server di GitHub (es. Zanuso, Cloudflare): vedi la nota nel file.

1. Apri `dealers.yaml` (icona matita) e **cancella le righe sbagliate** (pagine che non sono un elenco moto).
2. Per rigenerare la lista in futuro: **Actions → Trova concessionari → Run workflow**
   (raggio `250`, solo Yamaha `no`/`si`). Attenzione: sovrascrive `dealers.yaml`.
3. I concessionari ufficiali Yamaha con il solo mini-sito `it.yamaha-motor.eu/concessionari/...`
   caricano l'usato via JavaScript: il bot non può leggerli (nel CSV sono marcati). Di solito
   pubblicano anche su Subito/AutoScout24/Moto.it; se ne vuoi uno in particolare, mettilo su
   **Distill.io** (estensione browser gratuita, notifica quando la pagina cambia).
4. Per aggiungere un concessionario a mano, in fondo a `dealers.yaml`:
   ```yaml
   - name: Moto Esempio
     url: https://www.motoesempio.it/usato/
     location: Lodi (LO)
   ```
   Al giro successivo il bot memorizza le moto già presenti e ti avvisa solo delle nuove.

---

## Personalizzare (file `config.yaml`, modificabile da GitHub con la matita)

| Cosa | Dove | Esempio |
|---|---|---|
| Budget massimo | `filters.max_price` | `6500` |
| Anno minimo | `filters.min_year` | `2021` |
| Km massimi | `filters.max_km` | `30000` |
| Potenza | `filters.power` | `tutte` / `solo_a2` / `solo_piena` |
| Raggio | `home.radius_km` | `150` |
| Parole da escludere | `hard_negative_keywords`, `negative_keywords` | aggiungi righe |
| Disattivare una fonte | `sources.<fonte>.enabled` | `false` |

Note:
- Gli annunci senza prezzo/anno/km **non** vengono scartati dai filtri (meglio un avviso in più che una moto persa).
- Ogni MT-07 può essere depotenziata a 35 kW con il kit: con `solo_a2` vedi solo quelle **già** depotenziate.
- Se un annuncio già visto **abbassa il prezzo** ricevi un avviso 📉 RIBASSO (anche se prima era fuori budget).

## Come funziona

- **Subito**: API JSON usata dal sito (coordinate del comune → distanza esatta).
- **AutoScout24**: ricerca con raggio nativo `zip=20067&zipr=250`, ordinata per data.
- **Moto.it**: non ordina per data → legge le prime 4 pagine a ogni giro e fa una scansione completa ogni 2 ore.
- **Dueruote / inSella / Motomercato / concessionari**: parser generico che trova i link agli annunci MT-07
  nella pagina e ricava prezzo, km, anno, provincia e foto dalla "scheda" dell'annuncio.
- **Anti-duplicati**: per ogni fonte l'ID/URL dell'annuncio; tra portali diversi l'impronta
  *anno + prezzo (±100 €) + km (±500)* per le moto usate (≥1.000 km). Le targhe quasi mai sono pubblicate.
- **Anti-ricambi**: titolo deve contenere MT-07; prezzo minimo 1.500 €; parole "ricambi/accessori"
  applicate solo se l'annuncio non ha anno+km (così "MT-07 con scarico Akrapovic" passa).
- **Auto-diagnosi**: se una fonte non risponde per 2 ore (portali) o 12 ore (concessionari) ricevi un ⚠️ su Telegram.

## Fonti non automatizzabili (attivale a mano, 2 minuti)
- **Facebook Marketplace**: richiede login e blocca i bot. Nell'app: Marketplace → cerca "MT-07" →
  imposta posizione Paullo + raggio → **Salva ricerca / Attiva notifiche**.
- **Subito (backup istantaneo)**: nell'app Subito salva la ricerca "MT-07" con notifiche push attive:
  è il canale più veloce in assoluto per Subito.

## Problemi frequenti
| Sintomo | Causa / soluzione |
|---|---|
| ⚠️ *autoscout24: HTTP 403* | Blocco anti-bot sugli IP di GitHub. Riprova più tardi; se persiste, disattiva la fonte e usa l'alert nativo dell'app AutoScout24, oppure fai girare lo script su un PC/Raspberry di casa. |
| Nessun messaggio al primo avvio / run rossa "messaggi Telegram non inviati" | Controlla i segreti (token e chat id) e di aver premuto *Avvia* sul bot. Finché Telegram fallisce lo stato non viene salvato, quindi nessun annuncio va perso: verrà notificato al primo giro riuscito. |
| I run partono in ritardo | GitHub può ritardare i job pianificati di 5-20 minuti nelle ore di punta: è normale. |
| Workflow disattivato dopo 60 giorni | Succede solo se il repo resta fermo: riattivalo da Actions (il bot salva `seen.json` quando trova annunci, quindi di solito resta attivo). |
| Un concessionario dà sempre 0 annunci | Il sito carica le moto via JavaScript: rimuovilo da `dealers.yaml`; quasi sempre pubblica anche su AutoScout24/Moto.it/Subito. |

## Uso in locale (facoltativo)
```bash
pip install -r requirements.txt
python alert.py --dry-run --verbose     # mostra cosa notificherebbe e perché scarta il resto
python alert.py --only motoit --dry-run # prova una sola fonte
```
