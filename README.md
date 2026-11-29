# ps5-monitorMonitor disponibilità PS5 Digital Edition (825 GB)
Controlla ogni 3 minuti la pagina https://www.playstation.com/it-it/ps5/digital-edition-825-gb/ e invia una notifica ntfy solo quando lo stato passa a disponibile. Non acquista, non aggiunge al carrello, non fa login, non aggira CAPTCHA/code/blocchi.

⚠️ I termini d'uso di playstation.com vietano l'uso di bot per "monitorare" il sito. Lo usi consapevolmente, a tuo rischio. Il bot si identifica con un User-Agent onesto e fa una sola richiesta per esecuzione.

Segnale di disponibilità
Fonte	Usata?	Perché
GameCTA:<TIPO>:<AZIONE>:<SKU> nel payload della pagina, per lo SKU in <meta name="skus">	Sì	È il dato che pilota il pulsante d'acquisto (UNAVAILABLE → "Non disponibile per l'acquisto")
JSON-LD offers.availability	No	Riporta InStock anche a scorte esaurite
Testo "Scorte attualmente esaurite…"	No	Testo editoriale, non un dato
ADD_TO_CART o PREORDER → disponibile
UNAVAILABLE → non disponibile
Qualsiasi altro caso → errore (mai "disponibile"): HTTP ≠ 200, redirect, timeout, SKU diverso o assente, nessun GameCTA, tipi discordanti, tipo sconosciuto, pagina di blocco/coda.
Nota: al momento della scrittura tutti i prodotti erano UNAVAILABLE; il valore ADD_TO_CART è quello standard dei CTA PlayStation ma non è stato osservato dal vivo su questa pagina. Se comparisse un tipo nuovo, il bot segnala un errore con il tipo trovato.

Stato tra le esecuzioni
state.json viene salvato sul branch monitor-state (un solo commit, sovrascritto) solo quando cambia (cambio di stato o inizio di una serie di errori). Un errore non sovrascrive l'ultimo stato noto. Se la notifica ntfy fallisce, lo stato "disponibile" non viene salvato e la notifica viene ritentata alla prossima esecuzione.

Configurazione
Crea un repository GitHub pubblico e carica questi file (vedi "Limiti" per il perché del pubblico).

Topic ntfy: scegli un nome lungo e casuale (su ntfy.sh i topic sono pubblici per chi ne conosce il nome), es. ps5- seguito da 20+ caratteri casuali. Iscriviti al topic dall'app ntfy. Oppure/anche Telegram:

In Telegram scrivi a @BotFather → /newbot → ottieni il token (123456789:AA...).
Apri la chat con il tuo nuovo bot e premi Start (un bot non può scriverti finché non lo fai).
Apri https://api.telegram.org/bot<TOKEN>/getUpdates nel browser e copia message.chat.id (per un gruppo: aggiungi il bot al gruppo, scrivi un messaggio, l'id è negativo).
Nel repo, Settings → Secrets and variables → Actions (serve almeno un canale):

ntfy: secret NTFY_TOPIC (e facoltativo NTFY_TOKEN se usi un account/server ntfy con token)
Telegram: secret TELEGRAM_BOT_TOKEN e secret TELEGRAM_CHAT_ID
(facoltativo) Variable NOTIFY_ERRORS = true per ricevere una notifica silenziosa all'inizio di ogni serie di errori (di default gli errori compaiono solo come run fallite)
Con entrambi i canali configurati la notifica va su tutti e due; se uno fallisce lo stato non viene aggiornato e si ritenta all'esecuzione successiva (sul canale riuscito può arrivare un doppione).

Token per cron-job.org: crea un fine-grained personal access token (GitHub → Settings → Developer settings → Fine-grained tokens) limitato solo a questo repository, con permesso Actions: Read and write e nient'altro. Imposta una scadenza.

cron-job.org → Create cronjob:

URL: https://api.github.com/repos/<UTENTE>/<REPO>/actions/workflows/monitor.yml/dispatches
Schedule: ogni 3 minuti (non scendere sotto i 2, vedi "Limiti")
Advanced → Request method: POST
Headers:
Authorization: Bearer <TOKEN>
Accept: application/vnd.github+json
X-GitHub-Api-Version: 2022-11-28
Content-Type: application/json
Request body: {"ref":"main"} (usa il nome del tuo branch principale)
Risposta attesa: HTTP 204. Attiva le notifiche di fallimento di cron-job.org.
Prova a mano: Actions → Monitor PS5 → Run workflow.

Test offline: python3 -m unittest discover -s tests -v (girano anche in Actions a ogni push). Analisi di un HTML salvato: python3 monitor.py --parse-file pagina.html.

Limiti (verificati il 29/11/2026)
GitHub Actions: ogni 3 minuti ≈ 14.400 run/mese, ogni 2 minuti ≈ 21.600. Nei repository pubblici i runner standard sono gratuiti e non consumano la quota. Nei privati la quota inclusa è $12/mese (Free) o $18/mese (Pro/Team), cioè ~2.000 / ~3.000 minuti Linux a $0,006/min: non bastano nemmeno lontanamente. Senza metodo di pagamento l'uso viene bloccato a quota esaurita. Un run dura ~20-40 s, quindi a 2 minuti non si accavallano; se capita, il concurrency del workflow tiene in coda solo l'ultimo. I termini aggiuntivi di GitHub Actions vietano sui runner ospitati le attività "non collegate" al software del repository e i carichi sproporzionati: un monitor che gira di continuo è una zona grigia, e più è frequente più rischia una limitazione o la sospensione delle Actions sull'account. La disattivazione automatica dopo 60 giorni di inattività riguarda solo i trigger schedule, non workflow_dispatch. Il limite API di 5.000 richieste/ora del token è ampiamente rispettato (30/ora a 2 minuti).
cron-job.org: gratuito, intervallo minimo 1 minuto, POST con header e body supportati, timeout 30 s; disattiva il job dopo più di 25 fallimenti consecutivi.
ntfy.sh (gratuito, senza account): 250 messaggi/giorno; il bot ne invia al massimo pochi al giorno.
Telegram Bot API: gratuita; il limite indicativo è circa 1 messaggio/secondo per chat, irrilevante qui.
