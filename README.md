# JobScraper

Agrégateur d'offres d'emploi en France. Recherchez simultanément sur LinkedIn, HelloWork, France Travail, Welcome to the Jungle et Adzuna (Indeed, Monster...).

## Fonctionnalités

- **5 sources d'emploi** : LinkedIn, HelloWork, France Travail, WTTJ, Adzuna
- **Recherches indépendantes** : Une requête par expression et par source, puis fusion sans doublons
- **Catalogue persistant** : Toutes les découvertes sont enregistrées avant enrichissement
- **Classement par pertinence** : Une expérience inconnue reste visible, derrière une expérience compatible
- **Recherche géolocalisée** : Filtrage par ville et rayon (5-100 km)
- **Filtres avancés** : Type de contrat, expérience, télétravail, date de publication
- **Export flexible** : JSON, CSV ou affichage tableau
- **CLI intuitive** : Interface en ligne de commande avec Rich

## Installation

```bash
# Cloner le repository
git clone https://github.com/zeffut/jobscraper.git
cd jobscraper

# Créer un environnement virtuel
python -m venv .venv
source .venv/bin/activate  # Linux/macOS
# ou .venv\Scripts\activate  # Windows

# Installer les dépendances
pip install -e .
```

## Configuration

Copiez le fichier d'exemple et modifiez selon vos besoins :

```bash
cp .env.example .env
```

### Adzuna (optionnel)

Pour utiliser Adzuna (agrégateur Indeed, Monster, etc.), obtenez des clés API gratuites sur [developer.adzuna.com](https://developer.adzuna.com/) et ajoutez-les dans `.env` :

```env
ADZUNA_APP_ID=votre_app_id
ADZUNA_APP_KEY=votre_app_key
```

## Utilisation

### Recherche simple

```bash
# Recherche "python" à Paris
jobscraper search -k python -l Paris

# Recherche "data engineer" en CDI
jobscraper search -k "data engineer" -c cdi

# Recherche avec rayon de 25km autour de Lyon
jobscraper search -k développeur -l Lyon -r 25
```

### Options de recherche

```bash
jobscraper search [OPTIONS]

Options:
  -k, --keywords TEXT       Expression indépendante (peut être répétée)
  -t, --title TEXT          Intitulé recherché (requête dédiée et préférence)
  -l, --location TEXT       Localisation (ville, région) [défaut: France]
  -r, --radius [5|10|25|50|100]  Rayon de recherche en km
  -c, --contract [cdi|cdd|stage|alternance|interim|freelance]  Type de contrat
  -e, --experience [internship|junior|mid|senior|lead|director]  Niveau d'expérience
  -w, --workplace [on_site|remote|hybrid]  Type de lieu de travail
  --date [past_24h|past_week|past_month|any_time]  Date de publication
  --sort [relevance|date]   Tri des résultats
  -n, --max-results INT     Maximum par source après fusion et classement [défaut: 50]
  -s, --source [linkedin|hellowork|francetravail|adzuna|wttj|all]  Sources
  -o, --output PATH         Fichier de sortie
  --format [json|csv|table] Format de sortie [défaut: table]
  -d, --details             Récupérer les détails complets
  --exclude-over-100-applicants
                            Exclure les offres LinkedIn avec plus de 100
                            candidatures ou clics sur Postuler
```

### Exemples avancés

```bash
jobscraper search -t "Developpeur" -c cdi -c cdd --date past_month --sort date -n 100 --source hellowork -e junior -o ".\results\hw_jobs.json"


# CDI senior en remote, export JSON
jobscraper search -k "data engineer" -c cdi -e senior -w remote -o jobs.json

# Recherche sur WTTJ uniquement
jobscraper search -k python -l Paris -s wttj

# Recherche WTTJ précise dans le titre (évite les correspondances du résumé)
jobscraper search -t développeur -l Paris -s wttj

# Recherche sur toutes les sources
jobscraper search -k développeur -l Toulouse -s all

# Offres des 7 derniers jours, triées par date
jobscraper search -k devops --date past_week --sort date

# 100 résultats avec détails complets
jobscraper search -k react -n 100 --details -o react_jobs.json

# Exclure les offres LinkedIn avec plus de 100 candidatures ou clics
jobscraper search -k python -s linkedin --exclude-over-100-applicants -o jobs.json
```

### Recherche multi-requêtes et conservation

Chaque `-k` représente une recherche indépendante, en conservant les expressions
composées. Par exemple :

```bash
jobscraper search -k développeur -k "software engineer" -k "ingénieur logiciel" -k fullstack -k backend -k "développeur Java" -k "développeur C#" -l Paris -e junior -s all --format json -o jobs.json
```

Chaque source exécute toutes les expressions, puis fusionne les résultats par
identifiant. Une offre trouvée par plusieurs requêtes est enrichie une seule fois ;
`matched_queries` conserve les expressions qui l'ont trouvée pendant cette recherche.
`--title` ajoute une recherche sur l'intitulé (restreinte au champ titre sur WTTJ)
et contribue au score. Les mots-clés ne sont plus concaténés en une requête unique.

La localisation est transmise séparément : `location` sur LinkedIn, `l` sur HelloWork,
`where` sur Adzuna, `lieux` avec un code géographique sur France Travail, et les
coordonnées sur WTTJ. WTTJ utilise un rayon de 25 km autour de la ville en l'absence
de `--radius`. Pour la France entière, WTTJ utilise le filtre pays. Si un lieu ne
peut pas être résolu sur France Travail ou WTTJ, la recherche est élargie et un
avertissement est émis ; le lieu n'est jamais ajouté à l'intitulé.

Les offres sont enregistrées dans `data/jobs.sqlite3` **avant tout enrichissement**.
`JOBSCRAPER_DATA_DIR` permet de changer le répertoire. La table `jobs` conserve
la dernière fiche de liste (`listing_json`) et l'état enrichi (`job_json`) séparément ;
la table `discoveries` mémorise les requêtes ayant découvert chaque identifiant.
Les offres au-delà de la limite d'export restent dans ce catalogue. Une recherche
ultérieure ne supprime aucune offre précédemment découverte.

Les exports JSON/CSV et le tableau incluent le statut de vérification :

| Statut | Signification |
|--------|---------------|
| `verified` | Fiche de détail récupérée avec une description ou un profil candidat |
| `partial` | Fiche de liste seule, description absente ou détails incomplets/inexploitables |
| `retry_pending` | Échec réseau ou détails temporairement inaccessibles ; un nouvel essai reste possible |
| `unavailable` | Offre retirée (HTTP 404/410) ou archivée/non publiée sur WTTJ |

`enrichment_error` précise le motif d'un état incomplet. Une nouvelle recherche
réessaie les enrichissements ; une panne transitoire n'est pas mise en cache comme
un échec définitif. Une description déjà acquise est conservée si une tentative
ultérieure échoue. L'API Adzuna ne proposant aucun enrichissement supplémentaire,
ses résultats restent `partial`.

L'expérience, le contrat, l'entreprise, le lieu de travail et le salaire sont des
**préférences de classement**, appliquées après découverte aux données disponibles.
Les paramètres géographiques et temporels continuent de définir le périmètre
transmis aux sources. Le score `relevance_score` (0–100) privilégie les intitulés
correspondants et les préférences compatibles. Pour l'expérience,
`experience_match` distingue `compatible`, `unknown` et `incompatible` : à autres
critères égaux, une expérience compatible est mieux classée qu'une expérience
inconnue, elle-même mieux classée qu'une expérience incompatible. Les offres des
trois catégories sont conservées. Un champ non fourni par une source reste inconnu.

HelloWork et WTTJ sont enrichis automatiquement, sans nécessiter `--details`.
Le profil candidat prime pour déduire l'expérience, afin de ne pas utiliser
l'ancienneté de l'entreprise. Pour LinkedIn et France Travail, `--details` ou une
préférence d'expérience, de contrat ou de lieu de travail déclenche l'enrichissement.
Les durées reconnues sont classées à titre indicatif : moins de 3 ans = junior,
à partir de 3 ans = senior ; la borne basse d'une fourchette est utilisée.
Les formulations non reconnues restent indéterminées.

`--max-results` limite les résultats **par source après fusion et classement**.
Chaque expression dispose d'un budget de découverte de cette taille, arrondi à
la page entière pour conserver toutes les cartes déjà reçues. Les doublons ne
consomment pas plusieurs places dans l'export. Les appels de détail peuvent donc
porter sur davantage d'offres que la limite d'export. Le tri par défaut utilise
le score ; `--sort date` privilégie la date. L'option explicite
`--exclude-over-100-applicants` retire les offres concernées de la sortie LinkedIn,
tout en conservant leurs découvertes dans le catalogue.

Les requêtes HelloWork et WTTJ respectent respectivement `HELLOWORK_DELAY` et
`WTTJ_DELAY`. WTTJ utilise les nouveaux essais HTTP pour les erreurs transitoires.
Les limites de pagination des sources peuvent toujours limiter la découverte.

### Lister les sources

```bash
jobscraper sources
```

## Sources supportées

| Source | Statut | Description |
|--------|--------|-------------|
| LinkedIn | Actif | Offres d'emploi LinkedIn |
| HelloWork | Actif | Portail d'emploi français |
| France Travail | Actif | Ex Pôle Emploi |
| WTTJ | Actif | Welcome to the Jungle (startups) |
| Adzuna | Actif* | Agrégateur (Indeed, Monster...) |

\* Nécessite des clés API gratuites

## Structure du projet

```
jobscraper/
├── src/jobscraper/
│   ├── cli.py              # Interface ligne de commande
│   ├── config.py           # Configuration
│   ├── storage.py          # Catalogue SQLite des découvertes et enrichissements
│   ├── models/
│   │   └── job.py          # Modèles de données
│   ├── scrapers/
│   │   ├── base.py         # Classe de base
│   │   ├── linkedin.py     # Scraper LinkedIn
│   │   ├── hellowork.py    # Scraper HelloWork
│   │   ├── francetravail.py # Scraper France Travail
│   │   ├── wttj.py         # Scraper WTTJ (Algolia)
│   │   └── adzuna.py       # Client API Adzuna
│   └── utils/
│       └── geocoding.py    # Géocodage pour recherche par rayon
├── .env.example            # Template de configuration
├── pyproject.toml          # Configuration du projet
└── requirements.txt        # Dépendances
```

## Développement

```bash
# Installer les dépendances de développement
pip install -e ".[dev]"

# Lancer les tests
pytest

# Formater le code
black src/
isort src/
```

## Contribution

Les contributions sont les bienvenues ! N'hésitez pas à ouvrir une issue ou une pull request.
