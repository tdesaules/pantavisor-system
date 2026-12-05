# Mise à jour BSP/ESP : protocole A/B et limite du boot v1

**État au 5 décembre 2026.** La base usine utilise `emmc-generations-v2` avec
l'updater en ligne. Pour exécuter une mise à jour, voir
[le parcours après installation](postinstall.md). La suite retrace les étapes
de qualification : promotion et reboot sains sur carte, repli automatique en
VM, mais pas de preuve du repli OTA autonome sur la carte après blocage du
bootstrap.

## Pourquoi une nouvelle ABI de boot est nécessaire

`emmc-file-store-v1` utilise des chemins fixes pour le noyau, l'initramfs, le store
et les fichiers GRUB. L'EFI embarque aussi le secours et l'identifiant
d'installation. Remplacer deux fichiers séparément ne constitue pas une mise à
jour atomique. Remplacer le store par une image neuve détruirait les données Core.

Le module `tools/pvbuild/update_protocol.py` implémente un **prototype hors ligne**
de transaction, testé avec coupures injectées. Il n'est pas relié au boot v1 et
n'est volontairement pas exposé comme commande de mise à jour de carte.

## Protocole retenu pour une future ABI v2

1. Conserver le store et les volumes applicatifs hors des générations BSP.
2. Écrire les EFI dans un nouveau répertoire immuable de l'ESP ; fsync des
   fichiers et répertoires. Ne jamais écraser le secours connu fonctionnel.
3. Écrire noyau/initramfs/configuration dans une génération ext4 inactive,
   avec manifeste d'intégrité, puis fsync.
4. Vérifier les deux ensembles avant de remplacer atomiquement un unique
   sélecteur sur ext4. Garder la génération précédente.
5. Démarrer la nouvelle génération en essai avec un budget persistant. La
   confirmation exige Core Ready, heure synchronisée et, pour le profil k0s,
   API/nœud Ready. Une panne doit revenir à la génération précédente ou au secours.
6. Ne collecter les anciennes générations qu'après confirmation et conservation
   d'au moins une génération de repli.

Le prototype couvre les étapes de staging, sélection et rollback. Les tests
interrompent l'exécution après ESP, système, manifeste, avant et après sélecteur,
et refusent un EFI altéré. Il vérifie les transitions logiques ; un test Python
sur répertoires ne démontre pas la durabilité du firmware/FAT après coupure réelle.

### Essai et confirmation dans le modèle hors ligne

Le modèle distingue désormais la génération `active` confirmée et une candidate
`pending`. `begin_trial` vérifie les deux générations et conserve l'ancienne
active ; `choose_trial_boot` consomme durablement une tentative avant de rendre
la candidate sélectionnable. Une interruption avant son exécution consomme donc
une tentative sans rendre la candidate définitive. Un budget épuisé ou une
candidate altérée retourne à l'active ; une active elle-même altérée exige le
secours indépendant.

`confirm_trial` refuse une candidate non démarrée ou une santé incomplète : Core
Ready et heure synchronisée sont requis, ainsi que l'API et le nœud Ready pour
k0s. Les transitions d'essai utilisent un verrou exclusif et vérifient l'active
attendue pour refuser les opérations concurrentes ou périmées. Le store et les
données applicatives ne sont pas copiés ni remplacés par ces transitions.

Ces fonctions sont un **modèle de référence Python testé avec des interruptions
injectées**, pas du code exécuté par GRUB. Le raccordement au sélecteur de boot,
la collecte fiable des preuves de santé et les contrôles d'identité des montages
restent nécessaires avant d'exposer une commande de mise à jour réelle.

### Sonde du sélecteur GRUB/EFI

`tools/pvbuild/adapters/grub_ab.py` fournit un sélecteur expérimental séparé du
boot v1. Il lit un environnement de sélection sur ext4, consomme le budget avant
de lancer l'EFI candidate et conserve une tentative de repli vers l'EFI confirmée.
Un budget invalide ou l'absence de l'EFI confirmée conduit au secours indépendant.
Le chemin matériel exige l'UUID de l'ESP ; le marqueur de fichier et le support
MBR sont réservés au disque FAT virtuel de la sonde QEMU.

Le 14 novembre 2026, `python3 -m tools.pvbuild.ab_probe` a exécuté réellement
GRUB et les EFI de test sous QEMU, avec les résultats suivants :

| Cas | Séquence observée |
| --- | --- |
| Candidate jamais confirmée | B, B, A, secours |
| EFI candidate invalide | A, secours |
| Budget illisible | secours |
| EFI confirmée absente | secours |

Le fichier témoin de données est resté identique dans chaque cas. La sonde a
également révélé que le chainloader EFI de GRUB utilise `root` pour son handle
de périphérique : le sélecteur positionne explicitement `root` sur l'ESP avant
le chainloading, au lieu de conserver le disque mémoire du GRUB autonome.

Les preuves sont dans `artifacts/ab-dispatcher-probe-v4/`. Ces charges EFI sont
des marqueurs, **pas Linux ni le cluster**. La sonde ne qualifie donc ni le
démarrage d'une génération BSP, ni sa confirmation de santé, ni la migration
de la carte, ni la durabilité après coupure électrique réelle. L'installateur v1
n'utilise pas ce sélecteur.

La sonde `python3 -m tools.pvbuild.ab_linux_probe` a ensuite vérifié le repli
avec Linux/Core : démarrage de l'EFI confirmée, écriture d'une donnée Core,
rejet d'une EFI candidate invalide, nouveau boot Linux conservant cette donnée,
puis secours indépendant sans montage du store. Ses résultats sont dans
`artifacts/ab-linux-fallback-probe/results/results.json`. Le payload Linux reste
celui du boot v1 : cela ne constitue pas encore une migration générationnelle.

### Confirmation native expérimentale

`ventuno-bootctl ab-confirm` est réservé aux images portant explicitement
`/etc/ventuno-generations-v2`. Le helper compilé contrôle la génération et la
révision de la ligne de commande, une réponse de santé récente, Core et toutes
les applications Ready, ainsi que le signal de synchronisation de l'heure.
Il verrouille puis remplace atomiquement le sélecteur ext4 complet, conservant
la génération précédente. Un retour sain sur l'active efface la tentative sans
promouvoir la candidate rejetée. Le guard attend aussi la santé applicative avant
sa tentative de confirmation ; sans ce marqueur, le comportement v1 est conservé.

Les tests natifs couvrent promotion, confirmation du repli, mauvaise identité,
santé insuffisante/périmée, absence du marqueur, écriture concurrente et sélecteur
tronqué. La recette BSP inclut le helper, mais le générateur v1 n'active pas son
marqueur. La sonde `ab_linux_probe --confirmation` a confirmé une génération saine
en ARM64, redémarré sur elle et conservé la génération précédente ainsi que les
données Core. Les initramfs des deux générations portent des marqueurs distincts
observés depuis Core. Preuve :
`artifacts/ab-native-confirmation/linux-proof/results/results.json`.

Le traitement d'un démarrage défectueux est séparé d'une demande explicite de
secours : `ab-fail` épuise la tentative candidate pour permettre le repli ; une
génération déjà confirmée défaillante demande le secours. Le sélecteur expose ce
choix au payload EFI, qui ne laisse pas le verrou de secours v1 de la candidate
bloquer le démarrage de la génération précédente. Les sondes Linux sain et bloqué
ont réussi avec checkpoint dans `artifacts/ab-journal-checkpoint/`.

### Visibilité du sélecteur pour GRUB

Un essai avec candidat bloqué a montré que `rename` suivi de `fsync` pouvait
laisser le nouveau sélecteur dans le journal ext4 : Linux annonçait la
confirmation, mais GRUB lisait encore l'ancienne entrée. Le rejeu du journal sur
une copie du disque a confirmé cette cause.

Le helper natif vérifie donc la disponibilité de `EXT4_IOC_CHECKPOINT` avant
mutation, puis impose un checkpoint après le remplacement du fichier. Les flags
sont zéro : aucun discard ni effacement du journal. Il n'annonce pas de succès
si cette opération échoue. Le guard attend la fin effective du processus de
confirmation et peut retenter, sans bloquer l'alimentation du watchdog.
Un futur publisher en ligne doit appliquer la même contrainte ; le modèle Python
hors ligne et un simple `fsync` ne prouvent pas seuls la visibilité pré-boot.

Référence : [checkpoint du journal ext4](https://docs.kernel.org/filesystems/ext4/journal.html#journal-checkpoint).

La confirmation publie aussi `state/grubenv` avec la révision confirmée **avant**
de retirer la candidate du sélecteur. Tant que celle-ci est présente, le
dispatcher impose la révision de l'essai ou du repli. Après confirmation, GRUB
reprend `grubenv`, nécessaire au rollback des mises à jour applicatives. Sans cet
ordre, un changement simultané de génération et de révision pouvait redémarrer
sur l'ancien état après une confirmation réussie.

La sonde utilise désormais deux noms de révision et vérifie la révision réellement
exécutée au reboot. La nouvelle révision conserve les liens physiques vers les
objets exigés par Pantavisor. Les preuves sont dans
`artifacts/generation-revision-qualification/healthy-linked/results/results.json`
et `failed-bootstrap/results/results.json`. Les tests natifs injectent aussi des
échecs de checkpoint lors de chacune des deux publications.

## Points ouverts à l'issue de la première qualification hors ligne

- Verrouillage exclusif et contrôle UUID/identité des montages dans l'updater réel.
- Coupure QEMU puis carte à chaque frontière d'écriture, notamment sur FAT.

La promotion d'une seconde génération et le rollback d'un bootstrap bloqué ont
réussi sur la carte avec préparation hors ligne depuis le secours. Cet essai ne
couvrait ni les coupures électriques ni l'updater OTA ; leurs essais ultérieurs
sont décrits plus bas. Le contrat v1 reste le défaut des compositions ordinaires.

## Préparation opt-in d'un paquet générationnel

L'override `compositions/overrides/generations-v2.json` sélectionne explicitement
`emmc-generations-v2`. Un BSP doit annoncer ce contrat depuis son marqueur de
capacité construit ; les anciens BSP sont refusés. Avec k0s, le rendu exige aussi
le contrat de readiness native.

Le rendu ajoute le marqueur ABI correspondant à l'initramfs. `native-package`
prépare alors une génération initiale avec noyau/initramfs et EFI séparés, leurs
fichiers de vérification SHA-256, un sélecteur et des budgets distincts. Le store
et l'état applicatif restent partagés hors des générations. Le paquet reste
privé et marqué expérimental. Les outils préparent des fichiers seulement : ils
ne remplacent pas une installation existante ni ses données.

Le dispatcher vérifie l'EFI avant de la lancer ; le payload vérifie noyau et
initramfs avant démarrage. Les mises à jour applicatives à BSP inchangé sont
comparées aux fichiers de la génération réellement démarrée. Le harnais QEMU
conserve le contrat de boot demandé lors de la surcharge NTP et vérifie le nom
de génération transmis au noyau.

La préparation intégrée a passé les sept scénarios QEMU pour `base` et `k0s`,
avec reboot et rollback natif k0s. Les rapports privés
`artifacts/generation-package-qualification/full-base/results/results.json` et
`full-k0s/results/results.json` ont les SHA-256 respectifs
`988eb0a90aaf0e141fdcceee11e6f63b5615a80e4db40f0561b5bf4a0e77d487` et
`321984a1321c914c721183e15634e17df37a6db597ed8072d5e2671117537f48`.

La migration matérielle initiale et son reboot ont également réussi, avec store,
donnée Core et UID Kubernetes conservés ; voir le rapport matériel. Les scripts
privés de qualification passent par le secours et ne constituent pas un updater
OTA réutilisable. Ne pas utiliser un paquet contenant un store neuf comme mise à
jour des données d'une installation existante.

## Updater en ligne

Le service `ventuno-update-watch` reçoit les demandes dans le répertoire de
contrôle partagé avec Core. `ventuno-generation-update` utilise les paquets
Python de la distribution Yocto pour vérifier les identités de boot et les UUID,
prendre le même verrou que la confirmation native, matérialiser les fichiers et
liens d'objets de la révision, puis publier une candidate. Il démonte l'ESP après
les copies vérifiées et checkpoint le système ext4 avant la sélection. La donnée
applicative reste dans le store partagé. Le service ne redémarre jamais la carte.

`generation-update-package` prépare un paquet privé lié à l'installation, à la
génération et à l'état courants. `generation-update` le transporte via SSH à clés
épinglées, enregistre les objets et la révision par l'API Pantavisor, puis demande
le staging au service hôte. L'authentification est celle du canal de gestion SSH ;
les SHA-256 contrôlent l'intégrité, pas une signature de release indépendante.

Un hôte ancien sans ce service nécessite d'abord une génération qui l'embarque.
Le service est réservé au contrat v2. Une erreur de publication ou un délai de
réponse dépassé ne doit pas déclencher un reboot ou une nouvelle tentative
aveugle : la sélection peut déjà être publiée.

Les tests de transaction locaux et la sonde OTA QEMU passent : staging sans
redémarrage, promotion saine, reboot sur la révision confirmée, puis rollback
automatique d'un bootstrap bloqué avec conservation de la donnée Core. La sonde
utilise un disque FAT virtuel inscriptible ; elle ne prouve pas la durabilité
physique de l'ESP. Rapport privé :
`artifacts/live-generation-updater-json/qemu/results/results.json`, SHA-256
`c4aeeb4de8f70ce319fa8d21d1ed3236e2d8eb40bf1d1d463bf7a34072d78557`.

Deux défauts d'intégration ont été corrigés pendant cette qualification : le
service doit avoir `/sbin` dans son `PATH`, et les entrées JSON d'une révision
doivent être compactes **sans saut de ligne final**, contrairement au document
global `state.json`. Pantavisor compare le contenu exact de ces entrées.
Le premier essai matériel avec k0s a révélé un autre défaut : les répertoires
parents de la configuration matérialisée étaient créés en `0700`. Les contrôleurs
Kubernetes non privilégiés ne pouvaient plus lire `/etc/hosts`. Le PVC restait
lisible par IP de pod, mais le Service pointait encore vers l'ancienne adresse.
Le correctif rend ces répertoires traversables ; le test vérifie désormais la
relecture du PVC depuis un pod client via le nom DNS du Service après chaque
transition, ainsi que l'UID du nœud.

Les profils `base` et `k0s` corrigés ont passé le staging, la promotion, le reboot
et le rollback automatique sous QEMU. Les rapports privés sous
`artifacts/live-generation-updater-modes/` ont les empreintes suivantes :

| Rapport | SHA-256 |
| --- | --- |
| `qemu-base/results/results.json` | `1f667f305354281fb94c262b62596f29c2f508e148bbf1e36aabdb1d3584b277` |
| `qemu-k0s-reprise-20261204/results/results.json` | `ed580b819d1be1b646fec37a00c3b928078835a73b6ac5118950693f2704a311` |

Sur le VENTUNO Q, le staging en ligne corrigé, la promotion et le reboot de la
révision saine ont réussi avec vérification du Service Kubernetes et du PVC.
L'essai de panne n'a pas établi le retour autonome dans le délai de 1 000 s.
Après un redémarrage manuel, la génération saine était de nouveau accessible et
les données ont été vérifiées. Cela ne valide pas le rollback sans intervention.

L'inspection ultérieure depuis le secours a retrouvé deux journaux de boot hôtes
distincts de la candidate, tous deux avec `PID1_BOOTSTRAP_STALLED` et un watchdog
armé. Le budget lu était `ab_remaining=0`, `ab_fallbacks=1` ; le sélecteur avait
la génération saine active et aucune candidate en attente. Les journaux précoces
ne couvrent pas le moment du reset : ils ne permettent pas d'attribuer le délai
au watchdog, au firmware ou à la remise en réseau. Les traces privées sont sous
`artifacts/hardware-live-ota-modes/board/diagnostic-manual-restart/`.

### Restauration hors carte et coupures physiques du 5 décembre 2026

Depuis le secours, les GPT, l'ESP, la partition système et le NVMe ont été
sauvegardés hors carte. La restauration dans des fichiers indépendants a permis
de vérifier les systèmes de fichiers, les empreintes EFI/noyau/initramfs et
GGUF, l'état Pantavisor, la donnée Core et le témoin du PVC. Ce n'est pas un
boot physique d'une carte restaurée.

| Moment de la coupure | Résultat matériel |
| --- | --- |
| Génération NPU stable, après `sync`, hors OTA | Nouveau boot, même génération, identité du nœud conservée, PVC lu via le Service et réponse `42` du modèle. |
| Candidate saine sélectionnée par l'updater, avant son premier boot | Boot sur `locals/qual-npu-powercut-20261205`, confirmation, puis reboot normal sur la même génération. Les deux contrôles ont retrouvé l'état attendu, les données Core, le PVC et la réponse `42`. |

Rapports privés sous `artifacts/qualification-20261205/` :
`restore-copies-v4/result.json`, `powercut-baseline-after.json`,
`cut-after-select/after-power-cut.json` et
`cut-after-select/after-confirmation-reboot.json`.

La seconde coupure a eu lieu **après** la publication durable du sélecteur,
pas pendant une écriture FAT ou ext4. Elle ne démontre pas non plus le rollback
autonome d'une candidate bloquée : lors de l'essai instrumenté précédent, le
gardien a enregistré l'échec de santé à 183 s, la dernière mesure d'uptime à
192,81 s, sans preuve du reset suivant. Le repli et le secours sont conservés.
