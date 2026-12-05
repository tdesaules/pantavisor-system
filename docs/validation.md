# Validation locale du système

## Automatisation du 16 octobre 2026

- Builds KAS System/Core/k0s réussis avec les caches locaux existants ; durées
  enregistrées : environ 37 s, 28 s et 30 s. Ce ne sont pas des builds froids.
- Exports avec provenance de build, intégrité et capacités runtime vérifiées.
- Validation des trois descripteurs contre `schemas/component.schema.json`.
- Smoke ARM64 dans l'outillage : Bash, kubectl, k0sctl, k9s et k0s réussis.
- Images OCI ARM64 Core/k0s construites localement sous le tag `qualification`.
- Image d'outillage construite avec QEMU 10.2.2 compilé depuis l'archive épinglée.
- Les sept scénarios base ont réussi **dans cette image d'outillage** :
  `artifacts/qualification-base-20261016/results/`.
- Les six scénarios de panne/secours du profil k0s ont réussi :
  `artifacts/qualification-k0s-20261016-v2/results-faults/`.
- Le scénario fonctionnel k0s a également réussi : API et nœud Ready, PVC,
  DNS et HTTP inter-pods, reboot, conservation du token écrit avant reboot,
  retour au secours et vérification ext4 du système/store. Preuves :
  `artifacts/qualification-k0s-20261016-v2/results/`.
  Le premier essai avait révélé les sous-répertoires applicatifs manquants dans
  la fixture de disque ; le harnais les crée maintenant avant le démarrage.
- Contrôles locaux : 29 tests System, 10 tests Core et 8 tests k0s réussis.
- Workflows des trois dépôts contrôlés par actionlint 1.7.7.

Les nouveaux exports sont `dist/qualification-bsp-20261016/` côté System et
`dist/qualification-20261016/` côté producteurs. Leur provenance indique
`dirty: true` : ce sont des artefacts de développement, non publiables.

La validation matérielle et le build froid distant restent à exécuter. Le
prototype A/B est testé hors ligne et n'active pas une mise à jour sur le boot v1.
Voir [automation.md](automation.md), [hardware-qualification.md](hardware-qualification.md)
et [updates.md](updates.md).

Les sections ci-dessous décrivent les essais historiques précédant ces ajouts.

## Vérifié

- Builds KAS séparés : initramfs System, Core et k0s.
- Exports publics avec inventaires, SBOM et contrats runtime.
- Images OCI ARM64 locales pour Core et k0s.
- Exécution QEMU utilisateur : Bash 5.3.20, kubectl 1.36.4, k0sctl 0.33.1,
  k9s 0.51.0 et k0s v1.36.4+k0s.1.
- Assemblage local des profils base et k0s à partir des seuls exports.
- Tests de versions et commits indépendants, ABI/architecture incompatibles,
  altération de fichiers, bundles privés refusés et invariants de boot.
- VM base UEFI : système absent/illisible, store absent, environnement invalide,
  boot normal, reboot, secours, console série, coupure simulée et secours dédié.
- Synchronisation de l'heure depuis une RTC virtuelle à 1970 et publication du
  signal `time-ready` par Core, via un serveur NTP local de test.

Les builds ont réutilisé explicitement des caches publics de téléchargements et
sstate. Cela n'est pas une mesure de build froid. Les sources des composants
sont celles des nouveaux dépôts ; aucune donnée d'accès à la carte n'a été copiée.

## Corrections révélées par les essais

- Le contrôle du prochain boot passe désormais par `/run/platform/next` côté Core.
- Le DHCP du secours n'écrit plus dans le volume `/data` appartenant à Core.
- La VM utilise la même MAC dans le runtime et le secours, pour conserver le bail
  DHCP derrière les redirections SLIRP après reboot.
- Le réseau virtio de test n'utilise pas de ROM PXE.

## À qualifier séparément

- Cluster k0s complet avec les nouveaux chemins/configurations.
- Installation et essais matériels après extraction ; la carte est indisponible.
- Diagnostic du reset spontané du portage historique.
- Mises à jour atomiques du BSP et de l'ESP.
- CI et publication de chacun des trois projets.

Les preuves VM locales sont sous `artifacts/integration-split-base-v4/` et
`artifacts/integration-final-clock/`. Le rendu k0s avec noms et DNS personnalisés
est dans `dist/k0s-render-test/`.
Le contrôle nominal final de la nouvelle arborescence et du signal d'heure est
dans `artifacts/integration-final-layout/`, et le rendu courant dans
`dist/k0s-render-current/`.
Les artefacts et états privés restent ignorés par Git.

## Core unique avec clients Kubernetes inclus

Core produit désormais un seul export `dist/core/`, avec kubectl, k0sctl et k9s
obligatoires. Les profils System base et k0s consomment exactement ce même
composant ; seul le second ajoute le serveur k0s.

Le build, le packaging, l'image OCI et les versions des quatre binaires ARM64
(Bash compris) ont été vérifiés. Les deux assemblages sont dans
`dist/base-unified-core/` et `dist/k0s-unified-core/`.

Le scénario nominal, avec NTP, reboot, retour au secours et vérification ext4,
a réussi sur le QEMU 10.2.2 du poste :
`artifacts/integration-unified-core/results-host/`. Le premier essai du même
paquet dans l'image d'outillage QEMU 8.2 a rencontré un soft lockup noyau et un
timeout au deuxième boot. Cette différence d'environnement reste à diagnostiquer ;
elle ne constitue pas une validation de ce scénario dans l'image QEMU 8.2.

## Parcours usine et extension après installation — 5 décembre 2026

Sur des sorties privées neuves, `factory-image` a créé les deux fichiers FAT32 et
ext4 d'une personnalisation ARM64 avec CID de test. Vérification OpenSSH du
manifeste et des deux empreintes réussie. `mdir` retrouve `EFI/BOOT`,
`EFI/Pantavisor` et `EFI/generations`, sans `EFI/ubuntu` ; `debugfs` retrouve
uniquement `lost+found` et `boot` à la racine ext4 et un sélecteur de 1024
octets appartenant à root. Aucun disque de carte n'a été écrit.

### Du kit signé aux images privées

Archive locale : `dist/factory-kit-ventuno-q-20261205/pantavisor-ventuno-q-base-0.1.0.tar.gz`,
SHA-256 `eaf240292f3c3875f68de8bb7e46814a0d1d445dd1ec3d201c731785f35776d0`.
La clé d'essai a signé le kit issu du checkout propre System `7cd9098`. Il
contient les exports vérifiés BSP `30f116d9` et Core `e9d23528`, et les 70
fichiers d'outillage comparés à ce checkout. C'est une **qualification locale**
à partir d'exports existants, pas un nouveau build froid ni une Release publiée.

Après vérification OpenSSH et extraction sur un poste isolé du réseau, sans
checkout System monté, le CLI du kit a vérifié le bundle, extrait les modules
GRUB du paquet épinglé en cache et personnalisé une base neuve. `factory-verify`
a accepté les deux images et leur signature privée. Avec le même snapshot et
un export k0s séparé, `add-k0s` a produit le delta en conservant configuration,
clés, rootfs Core et install ID. Un CID différent ou une image altérée sont
rejetés avant le premier appel SSH.

Le fichier GPT produit par `factory-rescue-media` a démarré **seul en VM**.
SSH épinglé a retrouvé `/run/ventuno-recovery`, sans montage du store ni du
NVMe. `factory-flash` a refusé la machine QEMU générique dès le plan ; aucune
partition écrite. Reçu local `artifacts/factory-qualification-20261205/kit-results.json`,
SHA-256 `ca8c41cec93e60bbb2eaca3f21614542906524a94d8ee8f52c836e7e17b3041d`.

Dans le test de transport sur fichiers ordinaires, le chemin d'écriture
compressé a recopié les deux images, préservé un troisième fichier témoin et
arrêté le flash avant l'ESP en cas de relecture système divergente.

### Démarrer la base et ajouter des composants

La sonde suivante (deux bundles publics v2 compatibles avec l'updater, Core
identique ; accès registre pour la fixture Kubernetes) est rejouable :

```bash
python3 -m tools.pvbuild.factory_probe --base dist/factory-base \
  --k0s dist/board2-k0s-platform --modules artifacts/grub-tools/usr/lib/grub/arm64-efi \
  --output artifacts/factory-vm-new
```

Les partitions de la VM sont fabriquées par le même constructeur d'images ;
seul le chemin de disque du noyau est émulé. QEMU ARM64/UEFI 10.2.2 démarre
la base via `BOOTAA64.EFI` sur GPT/FAT, sans disque applicatif ; Core est le
seul conteneur. `add-k0s` et `generation-update` ont préparé et déposé la
nouvelle génération sans réinstaller le store. Au démarrage suivant avec le
disque applicatif virtuel, le même client SSH épinglé a relu le témoin Core.
Après un autre reboot : k0s `READY`, même UID, contenu du PVC relu via DNS et
Service Kubernetes. SHA-256 du rapport `qemu-results.json` conservé sous
`artifacts/factory-qualification-20261205/` :
`064231be3524f848a4b0ea6770bb2165c07d741c9b9fe5e39658ced945643edf`.

Sur un NVMe GPT virtuel exposé comme `/dev/nvme0n1p1`, `app-storage-init`
a successivement retourné `empty-ext4-plan`, `provisioned`, puis
`already-provisioned`. La série du contrôleur et le PARTUUID de la partition
étaient vérifiés par le même helper que pour une cible physique.

Une troisième application LXC de test (`sensor`, ABI `pantavisor-app-v1`,
processus `sleep`) a ensuite été préparée par `component-revision`, déposée
par `revision-stage` et activée par `pvcontrol cmd run` sur une copie de la VM
Core+k0s. Contrôles : absente avant activation, `STARTED` après, état JSON
exact et même témoin dans `/data` du Core. C'est une preuve d'ajout d'application,
pas une mesure provenant d'un capteur physique ni un build du squelette Yocto.

Sur des fixtures de composants, le remplacement du rootfs Core à contrat
identique ne transfère qu'un objet ; la configuration SSH, les volumes, le BSP
et l'état k0s sont conservés. Une modification du template LXC est refusée.

Cette VM ne teste pas le transport d'écriture sur l'eMMC physique, le contrôle
du numéro de série d'un vrai NVMe ni le choix du fichier EFI par le firmware
VENTUNO Q. Le flash/boot indépendant et le secours USB restent à qualifier sur
la seconde carte ; aucun tag ni résultat de publication ne découle de cet essai.
