# Installer le serveur Centreon Livestatus

Déploiement natif avec Ansible et systemd. Validé avec Centreon 24.10.12 et NagVis 1.10.6.

```text
Centreon Engine → Broker → MariaDB ← bridge Python ← NagVis (mklivestatus/TLS)
```

## Préparer les accès

Le bridge peut tourner sur le serveur NagVis ou sur une machine dédiée. Il utilise les bases `centreon_storage` et `centreon`, sur le même serveur MariaDB.

| Accès | Usage |
|---|---|
| Poste Ansible → serveur bridge : SSH + sudo | Installation et mises à jour |
| Bridge → MariaDB : TCP 3306 | Compte dédié, SELECT sur les tables nécessaires |
| Serveur NagVis → bridge : TCP 6557 | Lecture Livestatus via TLS |
| Administrateur NagVis → configuration NagVis | Déclaration du backend et copie du certificat CA |

Au pare-feu, ouvrir le port 6557 uniquement aux serveurs NagVis autorisés. TLS permet à NagVis de vérifier le certificat du serveur ; le bridge n'authentifie pas les clients. Le playbook ne configure pas le pare-feu.

En lecture seule : **aucun compte API Centreon, aucun accès aux fichiers Engine, aucun FIFO**. Les acquittements et plages de maintenance existants restent visibles ; leur création depuis le bridge est désactivée. Le service tourne sous l'utilisateur système non privilégié `centreon-livestatus`.

Prérequis à installer avant le playbook :

- Serveur bridge : Linux/systemd, Python 3.11+ avec `venv`/pip, OpenSSL ; accès à PyPI ou à un miroir pour les dépendances Python.
- Poste de déploiement : Git, Ansible, Python 3 et accès SSH/sudo au bridge.
- Centreon : Broker alimente les tables de `centreon_storage`, notamment `hosts` et `services`.

## 1. Préparer le dépôt et le compte SQL

Sur le poste Ansible :

```bash
git clone git@github.com:bsupervision/centreon-livestatus.git
cd centreon-livestatus
cp .env.native.example .env.native
chmod 600 .env.native
python3 scripts/grants.py --host 10.20.30.40 > grants.sql
```

Remplacer `10.20.30.40` par l'adresse source du bridge **vue par MariaDB**, y compris en cas de NAT. Le script génère les droits SELECT, sans créer le compte ni exécuter de SQL. Avec les valeurs par défaut, il accorde la lecture des tables de supervision dans `centreon_storage` et des deux tables `hostgroup`/`servicegroup` dans `centreon`.

Copier `grants.sql` sur le serveur MariaDB. Depuis une session SQL administrateur, créer le compte puis appliquer le fichier :

```sql
CREATE USER 'nagvis_bridge'@'10.20.30.40' IDENTIFIED BY 'REMPLACER_PAR_UN_SECRET';
SOURCE /chemin/vers/grants.sql;
```

Pour d'autres noms de compte ou de bases, passer `--user`, `--storage`, `--config` à `grants.py` et reporter les mêmes valeurs dans `.env.native`. Les identifiants administrateur MariaDB restent chez le DBA.

## 2. Renseigner l'environnement

Modifier `.env.native` sur le poste Ansible. Exemple à adapter :

```dotenv
CENTREON_DB_HOST=database.example.net
CENTREON_DB_PORT=3306
CENTREON_DB_USER=nagvis_bridge
CENTREON_DB_PASSWORD='REMPLACER_PAR_UN_SECRET'
CENTREON_STORAGE_DB=centreon_storage
CENTREON_CONFIG_DB=centreon
CENTREON_CACHE_TTL=1
CENTREON_INTERVAL_LENGTH=60

LIVESTATUS_BIND_ADDRESS=10.20.30.40
LIVESTATUS_PORT=6557
LIVESTATUS_TLS_SERVER_NAME=bridge.example.net

CENTREON_AUTH_ENABLED=0
CENTREON_COMMANDS_ENABLED=0
CENTREON_COMMAND_PIPES='{}'
```

Conserver les trois chemins `LIVESTATUS_TLS_CERT`, `LIVESTATUS_TLS_KEY`, `LIVESTATUS_TLS_CA` du fichier exemple et `CENTREON_HISTORY_MAX_ROWS=200000` (limite de lecture de l'historique). Ansible génère les certificats. `bridge.example.net` doit résoudre vers le bridge depuis NagVis. Le bind doit être une adresse IPv4 locale au bridge ; garder `127.0.0.1` seulement si NagVis tourne sur la même machine.

`CENTREON_INTERVAL_LENGTH` doit correspondre à **Administration → Paramètres → Supervision → Interval Length** dans Centreon : généralement `60`, contre `5` dans notre démo. Cette variable sert à interpréter les intervalles existants ; elle ne modifie pas la fréquence des checks. Le cache est ici réglé à `1` seconde pour les cartes rapides ; sa valeur par défaut est `5`. Une valeur plus courte augmente les lectures SQL.

Laisser `CENTREON_ENGINE_CONFIG` absent. Les [fonctions optionnelles](../README.md#optional-native-features) restent activables séparément.

## 3. Déployer et vérifier

Depuis le dépôt sur le poste Ansible :

```bash
ansible-playbook -i 'bridge.example.net,' -u deploy ansible/native.yml
```

Ajouter `-K` si sudo demande un mot de passe. Pour installer sur la machine courante : `ansible-playbook -i localhost, -c local ansible/native.yml`. Si nécessaire, ajouter `-e bridge_python=/usr/bin/python3.11`.

Le playbook installe le code et le virtualenv dans `/opt/centreon-livestatus`, la configuration dans `/etc/centreon-livestatus/bridge.env` et les certificats dans `/etc/centreon-livestatus/tls`. Il active le service au démarrage et termine par une lecture Livestatus via TLS sur les données Centreon.

Sur le serveur bridge :

```bash
sudo systemctl status centreon-livestatus
sudo journalctl -u centreon-livestatus -n 50 --no-pager
```

Puis suivre la [migration NagVis](migration-nagvis.md). Le playbook ci-dessus installe uniquement le bridge.

Pour une mise à jour : sélectionner la version du dépôt à déployer, modifier `.env.native` si nécessaire, puis relancer la même commande Ansible. Les changements redémarrent le service ; un certificat serveur expirant dans moins de 30 jours est renouvelé en conservant la CA. Une nouvelle CA doit être recopiée sur NagVis.
