# Qualification matérielle System 0.1.0

## Installation et preuves

La VENTUNO Q exécute réellement System `0.1.0`, Core `0.1.2` et k0s `0.1.2`,
depuis les exports immuables publiés. L'état installé a été comparé au `state.json`
personnalisé ; il ne s'agit pas d'une reconstruction locale des producteurs.

- BSP : `sha256:37bfa17473dfd7fc5f9a31168142fd4d6b65b378b7b93e6ec0a2d1b927e53873`.
- Core : `sha256:fc19c002b42a5130a771efc0549d8fcce18465fb8f2274232b919abeb61981c3`.
- k0s : `sha256:f24aafedaf7067a5f921a86a831ee36eee8c086d05f8ebf134c0d851ed6d9af1`.

Résultats du 12–13 novembre 2026 :

| Essai | Résultat observé |
| --- | --- |
| Profil base | SSH, DHCP, heure et clients Kubernetes fonctionnels |
| Reboot base | Boot ID changé, compteur Core incrémenté, fichier persistant conservé |
| Observation base | 3 619 s, 121 relevés, sans reboot inattendu ni perte de santé |
| Profil k0s | API/nœud Ready, pods système opérationnels |
| Fonctionnel k0s | DNS de service, trafic entre pods et PVC vérifiés |
| Reboot k0s | Identité de démarrage changée, données du PVC conservées |
| Observation k0s | 3 600 s, 120 relevés ; ressources Kubernetes de test nettoyées |
| Observation prolongée | Même boot ID après environ 24 h ; collecte discontinue |

L'observation prolongée comporte des trous et des timeouts SSH. Elle ne démontre
pas une disponibilité réseau continue sur 24 h. Les mesures accessibles donnaient
35,8–40,1 °C et plus de 13 Gio de mémoire disponible. Aucune cause n'est attribuée
aux interruptions sans preuves réseau ou console complémentaires.

Les preuves privées, scripts de déploiement ponctuels et sauvegardes sont dans
`artifacts/hardware-release-0.1.0/board/`. Ne pas publier les clés, stores ou
configurations Kubernetes. Les dix démarrages à froid, coupures physiques et la
durabilité A/B du firmware ne sont pas validés par ces essais.

## Administration du nouveau Core

La connexion SSH doit utiliser la clé et l'identité d'hôte épinglées du déploiement.
Dans Core :

```sh
export KUBECONFIG=/k0s-access/admin.conf
kubectl get nodes -o wide
kubectl get pods -A -o wide
kubectl get --raw=/readyz
cat /trial-status/health.status /trial-status/guard.status
cat /etc/pantavisor/core-release.json
```

Pour sélectionner le secours indépendant, **le nouveau chemin est
`/run/platform/next`**, pas l'ancien `/boot-control/next` du laboratoire :

```sh
printf 'recovery\n' > /run/platform/next && pvcontrol cmd reboot
```

Cette commande interrompt le cluster. Vérifier le changement de boot ID et
`/run/ventuno-recovery` avant une opération hors ligne. Une interruption SSH ne
prouve pas un échec du reboot et ne justifie pas de le renvoyer aveuglément.

## Retour arrière préparé

Le déploiement conserve l'ancien store, les anciens EFI et le cluster historique
dans des répertoires distincts. Le profil base qualifié est également conservé.
Les scripts `board/rollback-base.sh` et `board/rollback-k0s.sh` sont spécifiques
aux identifiants de cette installation et aux montages contrôlés du secours.
Ils restaurent les sélections précédentes, initialement en mode secours ; le
réarmement du boot normal est une opération séparée.

Le store historique et la configuration de démarrage disposent aussi d'une
copie locale vérifiée par SHA-256. Avant chaque nouvel essai de mise à jour,
sauvegarder hors ligne le store et les données du cluster courant. Le retour à
un rootfs précédent n'annule pas les migrations de données Kubernetes.

Ces procédures de restauration préparées ne constituent pas encore un updater
A/B automatique. Voir [le protocole BSP/ESP](updates.md).

## Essais de mise à jour à BSP inchangé

Avant les essais du 13 novembre, le cluster a été arrêté par passage au secours.
Le store de 4 Gio a été copié hors ligne avec SHA-256 identique. Les 1 808 fichiers
des données Kubernetes ont été copiés puis comparés par empreinte. Les copies
sur carte portent le suffixe `before-update-tests`.

L'image Core candidate est une image de qualification locale, avec un marqueur
distinct, pas une nouvelle release publiée. Son remplacement effectif a été
vérifié, puis confirmé après reboot avec état `DONE`, conservation du fichier
persistant Core et du même UID de nœud Kubernetes.

Une seconde révision démarrait volontairement Core sans signaler `READY`.
Pantavisor l'a marquée `ERROR` et a redémarré automatiquement sur la candidate
précédemment confirmée. Le contrôle de santé et l'identité du cluster ont été
revérifiés après ce retour.

Le retour explicite à `locals/0.1.0` a ensuite rencontré le budget de trois
démarrages rapprochés : le harnais n'attendait pas la fenêtre de stabilité du
guard. Le secours indépendant est resté accessible. Après collecte des traces
et réarmement, l'état exact de la release publiée, le fichier persistant Core,
le même UID de nœud et l'état `DONE` ont été vérifiés. Les essais suivants attendent
au moins 130 secondes de stabilité avant une nouvelle transition.

**Limite k0s actuelle :** son objectif Pantavisor est `STARTED`, contrairement à
Core (`READY`). Un processus de conteneur vivant ne démontre pas une API Kubernetes
saine. Un rollback déclenché par une vérification API depuis le poste doit être
rapporté comme une politique externe, pas comme une garantie native de la stack.

Les preuves privées sont dans `artifacts/hardware-update-qualification/`.

L'essai k0s a remplacé son rootfs puis confirmé la révision après reboot, avec le
même UID de nœud Kubernetes. La révision volontairement privée de serveur API
est pourtant restée `UPDATED` : son conteneur était `STARTED`. Le harnais externe
n'a pas réussi à restaurer automatiquement la release ; une commande explicite
ultérieure a restauré `locals/0.1.0`. L'état exact, le nœud `Ready`, son UID et
le watchdog armé ont alors été vérifiés après 130 secondes de stabilité.

La readiness native proposée dans les sources k0s/System n'est pas installée par
ces essais. Son build et sa qualification restent distincts de la preuve obtenue
avec la release `0.1.2`.

## Readiness native : preuve QEMU du 14 novembre

Les candidats locaux k0s et BSP ont été construits puis exportés avec provenance.
La nouvelle capacité `kubernetes-readiness-v1` empêche leur combinaison avec un
BSP antérieur incompatible. Deux défauts ont été identifiés et corrigés dans
les essais : le montage redondant du socket déjà injecté par Pantavisor et
l'identification erronée de l'appelant `k0s/k0s-system` au lieu de `k0s`.

Le scénario QEMU nominal exige maintenant le statut **Pantavisor** `READY` de
k0s, au-delà de `/readyz`. Une révision dont le processus ne signale jamais READY
est injectée, avec un délai de test de 20 secondes. Sans commande externe de
restauration, Pantavisor a produit `ERROR`, changé de boot ID et retrouvé l'état
précédent avec k0s READY. Le contenu du PVC a été relu après ce rollback.

| Preuve locale | SHA-256 |
| --- | --- |
| Descripteur BSP candidat | `5a256eb3df15d09776a4ecf925249a128bb59a0ab78b99779fa478aa5b116a84` |
| Descripteur k0s candidat | `5e85fc1afde61197fe8aeafbb1a557b02cd1225e41f5cd6e4adf4c22d86386da` |
| Bundle assemblé | `e17d2d64d854c4500964002c485af199b977c5dc7178ddf9480202cb5a59cd08` |
| Résultats du scénario | `510e38503aabdce893a51b22772379106b16a22b527825122b5366081d706692` |

Ces empreintes désignent des fichiers, pas des manifests ORAS publiés. Les preuves
sont dans `artifacts/native-readiness-qualification/native-rollback-cgroup-proof/`.
Ce succès démontre le rollback natif dans une VM ; il ne remplace ni la matrice
QEMU complète, ni l'essai matériel de ces candidats, ni leur publication.

La matrice QEMU complète a ensuite réussi pour les deux profils : sept scénarios
par profil, contrôle de reboot et, pour k0s, réseau/PVC et rollback natif. Les
rapports `full-base-cgroup/results/results.json` et
`full-k0s-cgroup/results/results.json` ont respectivement les SHA-256
`39d98baa2019dca70bc882bf379ebae0951e1c80acd93b73a2e0c683f824b3e9` et
`2f870e05b1a0287bdcd3f20171344fe86429804d91dd0728c220ea3970bc1783`.
Les candidats demeurent des builds locaux de qualification, non publiés.

## Candidat de readiness : essai matériel du 14 novembre

Après la matrice QEMU, le candidat a été préparé avec un clone du store existant
et les mêmes données Kubernetes. Le premier boot a été refusé : l'adaptateur de
déploiement avait enregistré la révision par `steps put`, sans matérialiser ses
fichiers JSON avant un boot direct. Le secours a permis de conserver les traces,
de matérialiser puis vérifier les 15 fichiers de l'état et de réarmer le boot.
Cette étape est indispensable lorsqu'on contourne la phase d'installation du
runtime pour une migration hors ligne ; elle n'est pas un défaut de k0s.

L'essai matériel suivant a réussi sans commande externe de restauration :

- candidat `locals/qual-native-readiness-20261114` actif, Core et k0s `READY` ;
- révision volontairement sans readiness marquée `ERROR` ;
- changement de boot ID et retour automatique au candidat précédent ;
- fichier persistant Core et UID du nœud Kubernetes conservés ;
- contenu du PVC relu après rollback ; ressources Kubernetes de test nettoyées.

Le rapport privé est `artifacts/hardware-native-readiness/board/result.json`.
L'état de référence a le SHA-256
`00051caaaa87fb37002a8451a6eff81a8fcbf57ce819818be39b8ffae508b9e9`.
La carte fonctionne à l'issue de cet essai sur ce **candidat local non publié**,
avec le démarrage publié précédent conservé. Ce résultat ne qualifie pas l'A/B
du noyau/initramfs/EFI, qui reste un chantier distinct.
Le binaire Kubernetes amont n'a pas changé dans cet essai : la conservation des
données ne démontre pas la réversibilité d'une migration de schéma entre versions
Kubernetes différentes.

## Migration matérielle générationnelle du 14 novembre

La carte a démarré avec le contrat opt-in `emmc-generations-v2`, puis a passé un
redémarrage normal : nouveau boot ID, même génération, Core et k0s `READY`, donnée
Core et UID Kubernetes conservés. Le budget de boot a été réarmé après la fenêtre
de stabilité. Les preuves privées sont dans
`artifacts/hardware-generations-v2/board/initial-boot-result.json` et
`normal-reboot-result.json`.

La migration a conservé le store par lien physique et vérifié une sauvegarde
compressée locale de son contenu avant modification hors ligne. Deux anciennes
EFI inactives ont été archivées avec vérification SHA-256 et adaptation de leurs
scripts de restauration. Le démarrage v1 précédent reste disponible.

Le premier vérificateur utilisait un chemin incorrect : Core reçoit uniquement
le sous-répertoire `state` dans `/boot-state`. Le contrôle corrigé lit donc le
budget exposé ; il ne prétend pas avoir lu directement le sélecteur ni les logs
hôtes. Cette étape valide la migration et le reboot, pas encore la promotion
d'une seconde génération ni son rollback matériel. Le candidat reste non publié.

## Promotion et rollback matériel d'une génération BSP

La qualification suivante a réussi le 14 novembre avec un nouvel initramfs et
une nouvelle révision `locals/qual-generation-update-20261114` :

- promotion automatique de la génération saine, puis reboot sur la même révision ;
- sélection d'une autre EFI injectant un blocage du bootstrap avant Pantavisor ;
- retour automatique à la génération saine, sans commande externe de restauration ;
- nouveau reboot réussi après rollback ;
- donnée Core, contenu du PVC et UID du nœud Kubernetes conservés ;
- lecture hors ligne du sélecteur confirmant l'active, l'absence de candidate et
  la conservation de la génération initiale ; ressources Kubernetes de test nettoyées.

La révision normale dans `grubenv` est publiée avant la confirmation du sélecteur,
avec checkpoint ext4. Ce correctif est couvert par les sondes QEMU à deux noms de
révision et par cet essai matériel. Les rootfs Core et k0s restent identiques :
aucun downgrade Kubernetes ni changement de version du noyau n'est qualifié ici.

La collecte initiale des logs a été corrigée : le boot ID vu dans Core n'est pas
celui de l'hôte. Les traces sont maintenant sélectionnées par génération et leurs
boot IDs hôtes conservés. L'arrêt de collecte est survenu après la promotion saine,
au secours, avant l'injection ; la reprise a vérifié le sélecteur et les empreintes
des fichiers déjà installés avant de poursuivre.

Le rapport privé `artifacts/hardware-generation-transition/board/result.json`
a le SHA-256 `f23cbb1e242c2db052279cd626bf318fc4f07825460c9ffdadada2704c8db465`.
La carte est laissée saine sur la génération
`5dc216b5539c43d88b8b1ebad41aeeab`, toujours **non publiée**.
La préparation s'effectue hors ligne depuis le secours : ce résultat ne qualifie
pas encore un updater OTA ni la durabilité après coupure électrique physique.
