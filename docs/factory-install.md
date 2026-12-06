# Installer System + Core sur une VENTUNO Q neuve

Objectif : partir du **layout GPT constructeur déjà présent** sur la carte à
installer. Pas de partitionnement, pas d'écriture sur NVMe, sur les partitions
firmware, `persist`, `boot0/1`, ni dans les variables UEFI. Ce n'est pas une
procédure pour une eMMC vierge. Le noyau et les firmwares Qualcomm proviennent
de paquets de distribution épinglés ; aucune arborescence Ubuntu n'est copiée.

| Cible | Contenu écrit |
| --- | --- |
| eMMC p71 (`system`, ext4) | `system.img` : noyau, initramfs, génération confirmée initiale, budgets, `pvstore.ext4` neuf avec Core |
| eMMC p69 (`efi`, FAT32, 512 Mio) | `esp.img` : `EFI/BOOT/BOOTAA64.EFI` (dispatcher), `EFI/generations/…` et `EFI/Pantavisor/recoveryaa64.efi` |
| NVMe | Absent ou inchangé |

Ce flash remplace les systèmes de fichiers concernés. L'espace après la fin
d'une image plus petite que sa partition n'est pas effacé de manière sécurisée.
Le firmware doit accepter le chemin de boot ARM64 standard ou une entrée dédiée
vers ce fichier. **À qualifier sur la seconde carte** : la première a utilisé le
chemin reconnu sous `EFI/ubuntu`, que l'image usine ne reproduit pas.

## 1. Préparer le poste et identifier la cible

Depuis la racine de `pantavisor-system` sur Linux : Python ≥3.11, Git, GNU tar,
cpio, kmod, SquashFS (`unsquashfs`), QEMU utilisateur ARM64 (`qemu-aarch64`),
GRUB (`grub-mkstandalone` ou `grub2-mkstandalone`, vérificateur de scripts et
modules **ARM64 EFI**), OpenSSH avec `ssh-keygen -Y`, e2fsprogs, dosfstools,
mtools et gzip. Exemple de paquets sur un poste Ubuntu 24.04 pour fabriquer
les images, la clé de secours et utiliser les commandes ci-dessous :

```bash
sudo apt-get install binutils ca-certificates cpio dosfstools e2fsprogs fdisk git \
  grub-common grub2-common gzip jq kmod mtools openssh-client python3 qemu-user \
  squashfs-tools tar uuid-runtime xz-utils zstd
```

Le reste se fait comme utilisateur ordinaire, sans montage privilégié. `oras`
sert uniquement aux entrées de registre. La qualification en VM demande en plus
QEMU système **10.2.2** et le firmware UEFI ARM64 ; la recette
[`build/Containerfile.tools`](../build/Containerfile.tools) les fournit. La
fabrication seule n'exige pas cette VM.

Sur **la seconde carte**, relever ces valeurs dans le système de maintenance
ou l'OS constructeur :

```sh
tr '\0' '\n' </proc/device-tree/compatible
cat /sys/class/block/mmcblk0/device/cid
lsblk -o NAME,SIZE,PARTLABEL,PARTTYPE,PARTUUID,FSTYPE,UUID
ip -br link
grep MemTotal /proc/meminfo
```

Il faut `arduino,monza`, l'eMMC `mmcblk0` et les numéros, labels et types de
[la politique carte](../boards/ventuno-q/factory.json). Sauvegarder hors carte
la GPT, l'ESP, le système et les données à conserver, avec contrôle d'empreintes
et restauration sur copies. Disposer du chemin de récupération constructeur et
de son [guide de flash](https://docs.arduino.cc/tutorials/ventuno-q/flash-image/).
Une détection USB EDL ne prouve pas une restauration. Le flasheur System utilise
SSH vers un **secours déjà en RAM** ; il n'est pas un programmeur EDL.

## 2. Choisir les deux composants publics

Utiliser des exports locaux qualifiés ou deux références ORAS *par digest* ;
ne pas substituer une image OCI de conteneur au composant. Le BSP doit annoncer
`emmc-generations-v2` **et embarquer l'updater**. Une ancienne release v1 ne
devient pas compatible en modifiant son `component.json`.

```bash
# BSP_REF et CORE_REF = références ghcr.io/...@sha256:... de la release choisie
python3 -m tools.pvbuild fetch-component --reference "$BSP_REF" --output dist/bsp
python3 -m tools.pvbuild fetch-component --reference "$CORE_REF" --output dist/core
python3 -m tools.pvbuild assemble --profile base --bsp dist/bsp --core dist/core \
  --override compositions/overrides/generations-v2.json --output dist/factory-base
python3 -m tools.pvbuild verify dist/factory-base
python3 -m tools.pvbuild boot-tools --output artifacts/grub-tools
```

Les contrôles locaux vérifient inventaire, ABI et provenance déclarée. Consulter
aussi la signature du producteur et les résultats de qualification de la release.
Réutiliser les répertoires d'entrée existants et vérifiés ; choisir des sorties
neuves, ne pas supprimer un export pour résoudre `FileExistsError`.

### Distribution publique (mainteneur)

Depuis un checkout propre et des exports producteurs propres, `factory-kit`
emballe le **bundle base vérifié** et `operator/` (CLI du même commit, politique
carte, compositions, init du secours et guides sous `operator/docs/`). C'est
l'archive à distribuer avec sa signature dans une Release de `pantavisor-system`.
Ne pas lui substituer une image de partition personnalisée. La CLI ne publie rien.

```bash
python3 -m tools.pvbuild factory-kit --bundle dist/factory-base \
  --signing-key "$RELEASE_SIGNER" --output dist/release-assets
```

Le destinataire disposant de la clé de confiance du mainteneur peut remplacer
l'étape d'assemblage ci-dessus par :

```bash
# Dans un script Bash ; KIT et TRUST sont des chemins absolus, TRUST contient
# « factory clé-publique » et provient d'un canal de confiance indépendant.
set -e
ssh-keygen -Y verify -f "$TRUST" -I factory -n pantavisor-factory-kit-v1 \
  -s "$KIT.sig" < "$KIT"
mkdir -p dist
mkdir -m 700 dist/from-kit
tar --no-same-owner -xzf "$KIT" -C dist/from-kit
cd dist/from-kit/operator
python3 -m tools.pvbuild verify ../base-platform
python3 -m tools.pvbuild boot-tools --output artifacts/grub-tools
```

Rester dans `operator/` pour les commandes suivantes et utiliser
`--bundle ../base-platform` au lieu de `--bundle dist/factory-base`. Les
modules GRUB sont obtenus par `boot-tools`. Le signataire de la
personnalisation peut être distinct du mainteneur. Ne pas utiliser les secrets
de l'App GitHub comme clés de signature SSH.

## 3. Personnaliser et signer

Copier [`devices/base.example.json`](../devices/base.example.json) vers
`devices/board2.local.json`. Mettre la MAC et l'interface Ethernet de la carte,
sa RAM réelle, un **nouvel UUID ext4** (`uuidgen`) pour `rootUUID` et la ligne
publique Ed25519 de l'opérateur dans `authorizedKeys`. Pas de champ `appStorage`
ni de clé d'hôte copiée. Le rendu crée une identité Dropbear unique et la réutilise
pour ce Core et ce secours. La clé cliente privée ne quitte pas le poste.

Pour une carte sans Ethernet, ajouter `"managementLink": "usb-ecm"` au JSON
privé. Le PC est hôte USB (USB-A → USB-C testé), avec alimentation séparée
de la carte. Core reçoit son adresse par DHCP sur `usb0` : activer le partage
IPv4 sur **cette interface USB uniquement**, avec DNS et accès NTP. Le secours
utilise l'adresse fixe `192.168.247.2/30` (poste : `192.168.247.1/30`).
La clé SSH attendue reste celle du manifeste. L'interface CDC Ethernet ne
fournit pas ADB. Conserver ce champ pour les révisions suivantes.

```bash
# Exemple d'initialisation du signataire local, une fois, dans un dossier privé.
mkdir -m 700 -p "$HOME/.local/share/pv-factory"
SIGNER="$HOME/.local/share/pv-factory/signer"
(umask 077
 ssh-keygen -t ed25519 -f "$SIGNER" &&
 printf 'factory %s\n' "$(cat "$SIGNER.pub")" > "$SIGNER.allowed")

read -r -p 'CID eMMC relevé sur la seconde carte : ' CID
```

Depuis la racine System ou depuis `operator/` du kit :

```bash
OUT=dist/board2
python3 -m tools.pvbuild factory-image --bundle dist/factory-base \
  --device devices/board2.local.json --cid "$CID" --signing-key "$SIGNER" \
  --grub-modules artifacts/grub-tools/usr/lib/grub/arm64-efi --output "$OUT"
python3 -m tools.pvbuild factory-verify --images "$OUT/images" --allowed-signers "$SIGNER.allowed"
```

Par défaut : `--store-mib 4096 --system-mib 8192`. Le système de fichiers
fourni fait cette taille, même si p71 est plus grande. Choisir ces tailles selon
l'espace eMMC réel **avant** le build, avec de la marge pour plusieurs générations,
les logs et les révisions. Ne pas utiliser `dd` sur le disque entier.

Conserver hors carte et en privé `state/`, `installation/`, `images/`, le JSON
device et la référence exacte du bundle. `images/factory.json.sig` est une
signature OpenSSH du manifeste (identité `factory`, namespace
`pantavisor-factory-v1`) ; les SHA-256 lient les deux images brutes. Vérifier
avec un `allowed_signers` de confiance conservé séparément, pas avec une clé
inconnue jointe au téléchargement. Cette signature n'est pas UEFI Secure Boot.
**Ne pas publier** l'image personnalisée ni l'EFI de secours (clé d'hôte privée).
Ce sont les composants publics, le code et la recette qui sont partageables.

## 4. Amorcer la maintenance indépendamment de p69/p71

Créer une image GPT/FAT du secours externe à partir de la paire signée :

```bash
python3 -m tools.pvbuild factory-rescue-media --images "$OUT/images" \
  --allowed-signers "$SIGNER.allowed" --output "$OUT/usb-rescue.img"
```

Le résultat est un fichier privé, n'écrit aucun périphérique et nécessite
`sfdisk` et `dd` sur le poste. Écrire **ce fichier USB**, avec l'imageur de
disques du poste, uniquement sur une clé USB effaçable identifiée par modèle
et capacité. Ne pas l'écrire sur l'eMMC : elle doit garder sa GPT constructeur.
Alternative sur un **support USB de test identifié** : utiliser une partition
FAT vide déjà préparée et placer
`installation/esp/EFI/ventuno/recoveryaa64.efi` sous `EFI/BOOT/BOOTAA64.EFI`.
Éjecter proprement, choisir l'USB pour **un démarrage** dans le firmware. Autre
possibilité depuis un GRUB ARM64 existant : sélectionner comme `root` la FAT du
support externe par son UUID, `chainloader /EFI/BOOT/BOOTAA64.EFI`, puis `boot`.
Vérifier sur la carte de test que ce chemin réellement disponible ouvre le
secours SSH en RAM et qu'il peut être repris après une panne d'ESP. **Ne pas
commencer le flash si ce test échoue** ; relever le comportement du firmware et
valider la procédure constructeur. Ne pas assimiler mass storage, Fastboot et EDL.

Brancher Ethernet/DHCP. Confirmer l'adresse par le bail DHCP de la MAC cible.
Les exemples suivants supposent le port par défaut 2222 et utilisent Bash, `jq`
et la clé privée cliente correspondant à la clé publique du rendu :

```bash
HOST=adresse-dhcp-de-board2
PORT=2222
KEY="$HOME/.ssh/board2"
KH="$OUT/known_hosts"
printf '[%s]:%s %s\n' "$HOST" "$PORT" "$(jq -r .sshHostPublicKey "$OUT/images/factory.json")" > "$KH"
conn=(--host "root@$HOST" --port "$PORT" --ssh-key "$KEY" --known-hosts "$KH")
ssh -F /dev/null -p "$PORT" -i "$KEY" -o IdentitiesOnly=yes \
  -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KH" "root@$HOST" \
  'test -f /run/ventuno-recovery && cat /proc/mounts'
```

En cas d'utilisation d'un secours antérieur, épingler **sa** clé connue pour le
flash et celle du nouveau rendu pour le premier boot. Ne pas résoudre une erreur
de clé en désactivant la vérification SSH.

## 5. Plan, écriture et premier boot

```bash
flash=(python3 -m tools.pvbuild factory-flash --images "$OUT/images"
       --allowed-signers "$SIGNER.allowed" --expect-cid "$CID" "${conn[@]}")
"${flash[@]}" --output "$OUT/flash-plan.json"
# Après contrôle du CID et des deux cibles dans ce plan, sur la carte effaçable :
"${flash[@]}" --apply --output "$OUT/flash-result.json"
```

Le poste vérifie la signature et les deux images avant toute écriture. Le secours
contrôle modèle, CID, GPT, labels/types/numéros, capacités et absence d'utilisation
des partitions. En mode `--apply`, le poste transmet les images compressées ;
le secours écrit et relit **p71 avant p69**. GPT, NVMe et NVRAM ne sont pas
modifiés. Le reçu local distingue le dernier transfert relu (`written`) de la
cible en cours (`inProgress`). Ce flash initial n'est pas une transaction A/B : si SSH disparaît
pendant l'écriture ou la relecture, rester/revenir au secours externe, inspecter
les empreintes, les montages et `/run/pantavisor-factory.lock`. Ne pas redémarrer
sur une ESP partiellement écrite. Ne retirer un verrou résiduel qu'après avoir
établi qu'aucun transfert n'est en cours.

Après les deux relectures réussies, retirer le média de maintenance, demander
**un seul** reboot (`sync; reboot -f` dans le secours). Sélectionner l'entrée
ARM64 de l'eMMC si nécessaire. Sur la seconde carte on doit prouver, à froid
et sans NVMe : login SSH avec la clé attendue, `core` seul et `READY`, même
installation/génération que le manifeste dans `/proc/cmdline`, `time-ready`,
persistance d'un témoin dans `/data` après reboot. Tester ensuite l'aller-retour
au secours et sa capacité de redémarrer sans les fichiers de p71.
Le [manuel d'exploitation](operations.md) précise les observations et le réarmement.
Garder la première carte intacte jusqu'à la qualification physique de ce parcours.
