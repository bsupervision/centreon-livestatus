# Remplacer l'ancien backend PHP dans NagVis

Prérequis : [bridge installé et vérifié](installation-native.md). Version NagVis validée : **1.10.6**, avec son backend `mklivestatus` livré d'origine et le support `tcp-tls`.

L'ancien [backend Centreon Broker PHP](https://gist.github.com/ErrafayM/d6a311137bf59eed24411cfee16b237e) (`GlobalBackendcentreonbroker.php`) lit directement MariaDB. Après migration, NagVis interroge le bridge Python, qui effectue les lectures SQL. Le PHP standard de NagVis reste nécessaire.

## 1. Sauvegarder et repérer le backend

Sur le serveur NagVis, adapter le chemin de configuration (`/usr/local/nagvis/etc`, `/etc/nagvis` ou `/opt/nagvis/etc` selon l'installation) :

```bash
nagvis_etc=/usr/local/nagvis/etc
nagvis_backup=/root/nagvis-etc-$(date +%Y%m%d-%H%M%S)
sudo cp -a "$nagvis_etc/." "$nagvis_backup"
```

Sauvegarder également les cartes si leur répertoire `mapcfg` est extérieur à `etc`. Repérer dans `nagvis.ini.php` la section utilisant l'ancien backend, par exemple `[backend_centreon]` avec `backendtype="centreonbroker"`. **Conserver cet identifiant**, ici `centreon` : les références `backend_id` des cartes continueront à fonctionner. Garder les modules d'authentification et les droits utilisateurs/cartes existants.

Si l'ancien `dbinstancename` limitait les données à un poller, vérifier le périmètre attendu avant de basculer : le bridge lit tous les pollers présents dans la base. Il ne reprend pas ce filtre automatiquement. Vérifier en particulier les groupes, cartes automatiques et filtres dynamiques.

## 2. Copier la CA

Sur le serveur bridge :

```bash
sudo install -m 0644 /etc/centreon-livestatus/tls/ca.crt /tmp/centreon-bridge-ca.crt
```

Puis sur le serveur NagVis :

```bash
scp deploy@bridge.example.net:/tmp/centreon-bridge-ca.crt /tmp/centreon-bridge-ca.crt
sudo install -D -m 0644 /tmp/centreon-bridge-ca.crt /etc/nagvis/bridge-ca.crt
```

Copier uniquement ce certificat public ; les clés privées restent sur le bridge. Le fichier et ses répertoires doivent être lisibles par l'utilisateur PHP de NagVis.

## 3. Remplacer la configuration du backend

Dans `nagvis.ini.php`, remplacer les paramètres de l'ancienne section en conservant son nom. Exemple pour l'identifiant `centreon` :

```ini
[backend_centreon]
backendtype="mklivestatus"
socket="tcp-tls:bridge.example.net:6557"
verify_tls_peer=1
verify_tls_ca_path="/etc/nagvis/bridge-ca.crt"
timeout=30
```

Retirer de **cette section** les anciens `dbhost`, `dbport`, `dbname`, `dbuser`, `dbpass`, `dbinstancename`. Conserver les éventuelles options communes utiles à l'installation, par exemple `htmlcgi`. Aucun identifiant SQL n'est nécessaire dans ce backend NagVis.

Une fois toutes les sections utilisant l'ancien connecteur migrées, déplacer sa classe tierce dans la sauvegarde. NagVis découvre les classes de backend présentes, même celles qui ne sont plus sélectionnées ; un ancien fichier incompatible peut donc encore empêcher son chargement. Adapter le chemin et le nom à votre connecteur :

```bash
sudo mv /usr/local/nagvis/share/server/core/classes/GlobalBackendcentreonbroker.php "$nagvis_backup/"
```

Le nom dans `socket` doit correspondre à `LIVESTATUS_TLS_SERVER_NAME`. Sur une ancienne version qui ne reconnaît pas `tcp-tls` ou les paramètres TLS, mettre NagVis à niveau vers une version compatible. Aucun fichier du code NagVis n'est à patcher.

Pour une installation neuve, ajouter `backend="centreon"` dans la section `[defaults]` existante, ou sélectionner ce backend dans les propriétés des cartes. Pour une migration conservant l'identifiant, garder les références déjà en place. Les noms d'hôtes et descriptions de services doivent correspondre à Centreon.

Le mode de base utilise `only_permitted_objects=0` dans `[global]` (valeur par défaut de NagVis). Si votre installation utilisait `only_permitted_objects=1`, conserver ce réglage et configurer d'abord le [filtrage Centreon optionnel](../README.md#optional-native-features). Les droits sur les cartes ne remplacent pas un filtrage par objet ; désactiver ce dernier modifierait les accès.

Corriger aussi les liens `hosturl`, `serviceurl`, `hostgroupurl`, `servicegroupurl` de `[defaults]` s'ils pointent encore vers les anciens CGI. Une destination simple est `https://centreon.example.net/centreon/monitoring/resources`. Les commandes du bridge restent désactivées avec `CENTREON_COMMANDS_ENABLED=0`.

## 4. Régler le rafraîchissement

Modifier les deux valeurs de la section `[worker]` existante :

```ini
[worker]
interval=5
updateobjectstates=5
```

`interval` règle le passage du worker ; `updateobjectstates` règle la durée de conservation des états dans le navigateur. Modifier uniquement `interval` laisse les états en cache pendant 30 secondes par défaut.

| Niveau | Réglage |
|---|---|
| Centreon | Fréquence des checks dans les hôtes/services ou leurs modèles |
| Bridge | `CENTREON_CACHE_TTL=1` dans `.env.native`, puis relancer Ansible |
| NagVis | Les deux paramètres `[worker]` ci-dessus, puis recharger complètement les cartes dans le navigateur |

Un check toutes les 5 secondes ne garantit pas un affichage moins de 5 secondes après son exécution : Broker/MariaDB, le cache du bridge et le polling du navigateur ajoutent du délai. `CENTREON_INTERVAL_LENGTH` doit refléter le réglage Engine existant ; le changer pour accélérer NagVis serait incorrect.

## 5. Valider et dépanner

Depuis le serveur NagVis, vérifier la connexion TLS et le nom du certificat :

```bash
timeout 10 openssl s_client -connect bridge.example.net:6557 \
  -servername bridge.example.net -verify_hostname bridge.example.net \
  -CAfile /etc/nagvis/bridge-ca.crt -verify_return_error < /dev/null
```

Attendu : `Verify return code: 0 (ok)`. Recharger NagVis, ouvrir une carte existante et vérifier les hôtes/services, les groupes et les listes proposées dans l'éditeur. Comparer les états et dates de dernier check avec Centreon sur plusieurs rafraîchissements.

| Symptôme | À vérifier |
|---|---|
| Connexion refusée / timeout | Service systemd, DNS, bind privé et flux NagVis → bridge:6557 |
| Erreur de certificat | CA copiée, droits de lecture PHP et nom du serveur ; conserver `verify_tls_peer=1` |
| TLS fonctionne en CLI, erreur depuis NagVis | Accès réseau et certificat pour l'utilisateur PHP ; logs du serveur web et éventuels refus SELinux |
| Erreur SQL / réponse Livestatus 503 | Journal du bridge, compte SQL et adresse source, droits générés, noms/schéma des bases |
| Backend inconnu ou ancienne erreur PHP | Section sélectionnée par les cartes et `[defaults]`, ancien `backendtype` encore référencé ou classe tierce encore chargée |
| Erreur `AuthUser` | `only_permitted_objects=1` avec filtrage bridge désactivé ; configurer les ACL avant la bascule |
| Objets absents | Noms exacts, objets activés, tables `hosts`/`services` alimentées par Broker |
| États trop lents | Les deux valeurs `[worker]`, cache bridge et délai de mise à jour SQL par Broker |

Une fois les cartes validées, l'ancien backend PHP n'est plus utilisé. Garder sa sauvegarde pour le retour arrière ; retirer son accès SQL seulement s'il est dédié à cet ancien backend.

Pour revenir en arrière, restaurer la classe PHP déplacée et `nagvis.ini.php` depuis `$nagvis_backup`, puis recharger les cartes. Restaurer aussi les fichiers de cartes uniquement s'ils ont été modifiés. Si NagVis a été mis à niveau, revenir à la version compatible avec l'ancien connecteur. Le bridge peut rester installé pendant ce retour arrière.
