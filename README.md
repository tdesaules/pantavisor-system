# Pantavisor System

Socle système et assembleur de plateformes Pantavisor pour **Arduino VENTUNO Q**.
Version du projet : [`VERSION`](VERSION).

**Installation neuve : System + Core sur eMMC, sans NVMe ni serveur Kubernetes.**
Le kit distribuable contient les composants publics, les outils et le manuel.
Sur le poste de l'opérateur, il produit deux images de partitions propres à la
carte. L'ajout ultérieur de k0s ou d'une application est une mise à jour du
système installé, sans nouveau flash.

| Je veux… | Parcours |
| --- | --- |
| Préparer, signer, vérifier et flasher la seconde carte | [Installation usine](docs/factory-install.md) |
| Me connecter, administrer, sauvegarder ou revenir au secours | [Exploitation](docs/operations.md) |
| Ajouter k0s, remplacer Core ou installer une application | [Composants après installation](docs/postinstall.md) |
| Produire un composant rootfs indépendant | [Guide producteur](docs/develop-component.md) |

System construit son BSP/initramfs et consomme des composants externes :

```text
pantavisor-core ── composant Core ───────┐
                                       ├─ System → état privé → EFI/store
pantavisor-k0s ─── composant k0s ────────┤
                  BSP System ──────────┘
```

Il ne construit pas les images Core/k0s et n'importe pas leur code Python.
Chaque composant conserve sa version, son contrat et sa provenance. Les sources
des producteurs ne sont plus nécessaires une fois leurs exports obtenus.

## Structure

| Dossier | Responsabilité |
| --- | --- |
| `boards/ventuno-q/` | BSP public épinglé, sélection des modules/firmwares et paramètres du portage |
| `runtime/boot/` | Bootstrap Pantavisor, watchdog, stockage et services hôte |
| `recovery/` | Init du secours indépendant, distinct des services Core |
| `build/meta-system/` | Recettes et correctifs Yocto du système seulement |
| `kas/system.yml` | Construction de l'initramfs, sans targets Core/k0s |
| `compositions/` | Profils base/k0s et surcharges de déploiement |
| `devices/base.example.json`, `devices/example.json` | Entrées base sans NVMe, puis exemple avec stockage applicatif |
| `tools/pvbuild/` | BSP, vérification des composants, assemblage, rendu et EFI |
| `tests/` | Contrats d'artefacts, compatibilité, cpio, firmware et boot |
| `docs/` | Interfaces et utilisation locale |

Le runtime hôte du premier portage conserve certains noms internes `ventuno-*`.
Ils appartiennent à System et ne sont pas des dépendances de Core ou de k0s.
Le laboratoire historique et ses identifiants de carte n'ont pas été importés.

## Parcours local

Prérequis de base : Linux, Python ≥3.11, Git, [Task](https://taskfile.dev/) v3 et Podman rootless.
`task --list` affiche les tâches disponibles. Sans argument, `task` lance `build`.
Le packaging BSP utilise GNU tar, `ar`, zstd et `depmod`.

```sh
task check
task build
python3 -m tools.pvbuild package-bsp --output dist/bsp
```

Les caches publics sont facultatifs : `DOWNLOAD_CACHE`, `SSTATE_CACHE` pour le
build et `VENDOR_CACHE` pour les paquets du BSP. Leurs chemins sont fournis par
l'utilisateur ; aucune ancienne arborescence de dépôt n'est requise.

Après construction et export dans les dépôts producteurs :

```sh
python3 -m tools.pvbuild assemble --bsp dist/bsp \
  --core ../pantavisor-core/dist/core --output dist/base-platform

python3 -m tools.pvbuild assemble --profile k0s --bsp dist/bsp \
  --core ../pantavisor-core/dist/core --k0s ../pantavisor-k0s/dist/base \
  --output dist/k0s-platform

python3 -m tools.pvbuild verify dist/k0s-platform
```

Ces chemins voisins sont seulement des exemples d'emplacement **des artefacts**.
Les deux profils consomment le même Core, incluant les clients Kubernetes ;
le profil k0s ajoute uniquement le serveur et son intégration.
Une copie dans n'importe quel autre répertoire convient. `--version` définit la
version System de l'assemblage, indépendamment des versions des composants.
`--override` surcharge explicitement les paramètres de composition.

Pour obtenir ultérieurement un composant depuis un registre, utiliser
`fetch-component --reference ghcr.io/...@sha256:... --output <répertoire>` avec
ORAS installé. Le même validateur contrôle les composants locaux et téléchargés.
Il attend l'artefact rootfs associé, pas un tar de couche d'image arbitraire.

## Rendu privé et boot natif

Pour le parcours historique de préparation d'une arborescence, créer
`devices/ma-carte.local.json` depuis le modèle adapté au profil et fournir une clé publique
Ed25519. Les UUID et numéros de série doivent correspondre au matériel cible.

```sh
python3 -m tools.pvbuild render --bundle dist/k0s-platform \
  --device devices/ma-carte.local.json --output dist/device-state

python3 -m tools.pvbuild boot-tools --output artifacts/boot-tools

python3 -m tools.pvbuild native-package --state dist/device-state \
  --system-uuid <UUID-systeme> --esp-uuid <UUID-FAT> \
  --grub-modules artifacts/boot-tools/usr/lib/grub/arm64-efi \
  --output dist/installation
```

Le rendu et les EFI contiennent une clé d'hôte : **ce sont des sorties privées**,
exclues de Git et distinctes des composants publics. Ces commandes préparent des
fichiers ; elles n'écrivent pas une carte ni ses variables UEFI.

## Outillage et VM locale

Une image d'outillage fournit les dépendances de rendu et de qualification :

```sh
podman build -t localhost/pantavisor-system-tools:dev -f build/Containerfile.tools build
podman run --rm --security-opt label=disable -v "$PWD:/work" \
  localhost/pantavisor-system-tools:dev integration \
  --bundle dist/base-platform \
  --grub-modules artifacts/boot-tools/usr/lib/grub/arm64-efi \
  --output artifacts/integration-base
```

Ce harnais utilise uniquement des VM locales, des UUID fictifs, un serveur NTP
local et des clés éphémères. Il teste boot, reboot, persistance, secours,
console, partition absente/illisible et coupure simulée. Le profil k0s ajoute les
contrôles API/nœud Ready, DNS, trafic entre pods et PVC après reboot.

Avec le Core unique incluant les clients Kubernetes, le scénario nominal a été
validé avec QEMU 10.2.2 sur le poste. L'essai dans l'image d'outillage QEMU 8.2
a rencontré un verrouillage noyau ; voir [les détails de validation](docs/validation.md).

## État et limites

Le BSP reste épinglé au noyau 6.8.0-1084-qcom. Les essais de migration et de
persistance sur la première carte sont consignés dans le
[rapport matériel](docs/hardware-release-0.1.0.md). Ils ne qualifient ni un
flash usine via le chemin EFI standard sur une seconde carte, ni tous les resets
avant Linux. Voir [OTA et limites observées](docs/updates.md). Les générations
v2 sont un choix explicite : les compositions ordinaires conservent leur défaut v1.
Les artefacts publiés antérieurs à l'updater ne permettent pas le parcours usine.

Voir [les contrats et frontières](docs/components.md) et
[la validation locale](docs/validation.md).

La [migration CI vers les Docker Actions](docs/ci-migration.md) précise l'ordre
d'activation, les références des producteurs et les preuves de qualification.
