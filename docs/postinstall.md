# Modifier un système installé sans reflasher l'eMMC

| Changement | Préparation | Staging | Activation |
| --- | --- | --- | --- |
| Nouveau composant simple, ou remplacement d'un rootfs à contrat identique | `component-revision` | `revision-stage` | `pvcontrol cmd run locals/...` |
| Base usine → k0s avec NVMe et nouveau bootstrap | `add-k0s` | `generation-update` | `pvcontrol cmd reboot` |
| Autre modification du noyau/initramfs/EFI | `generation-update-package` sur un état rendu et vérifié | `generation-update` | reboot |

`native-package` et `factory-flash` créent un **store neuf** : ne jamais les
utiliser comme mécanisme de mise à jour. Toutes les préparations ci-dessous
sont hors ligne sur le poste, sans appel à la carte. La livraison est distincte.
Le port SSH, l'IP DHCP et les fichiers privés sont ceux de l'installation.
Exemples Bash depuis le dépôt System :

```bash
OUT=dist/board2
# À la première installation seulement ; plus tard utiliser l'état confirmé actuel.
INSTALLED="$OUT/state"
conn=(--host "root@$HOST" --port "$PORT" --ssh-key "$KEY" --known-hosts "$KH")
ss=(ssh -F /dev/null -p "$PORT" -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes
    -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KH" "root@$HOST")
"${ss[@]}" 'cat /proc/cmdline /pantavisor/device-meta/pantavisor.revision; pvcontrol containers ls'
```

Le dossier `--installed-state` est le **rendu privé exact** conservé sur le
poste, pas la seule sortie de `steps ls`. Vérifier `pvcontrol steps get current`
et la révision active. Si l'inventaire diffère, ne pas appliquer un diff construit
à partir d'une autre carte : retrouver l'état et les objets correspondants. Les
commandes de staging refusent un état de départ différent. Garder `installation/`
du flash initial (install ID, UUID et secours) également après les mises à jour.

## Ajouter k0s pour la première fois

1. Partir d'une **base v2 avec le service OTA** (`/run/platform/generation-update`
   dans Core). Garder Core accessible et son SSH épinglé. Un ancien BSP v1 ne
   devient pas v2 par une commande applicative. Choisir un export k0s ARM64
   `pantavisor-k0s-v1` avec signal natif et un BSP v2 compatible ; idéalement le
   même BSP que la base usine. Un remplacement intentionnel doit conserver le
   support de la carte et de l'updater pour les générations suivantes. Si le
   descripteur BSP, le noyau ou l'initramfs diffèrent de l'installation
   initiale, relire et réintégrer leurs adaptations (pilotes,
   firmware, etc.) dans la cible avant d'utiliser `add-k0s --replace-bsp`.
2. Identifier un NVMe **appartenant à la carte de test** par série, UUID ext4 et
   PARTUUID GPT (`lsblk`, `blkid -p`, `/sys/class/nvme/nvme*/serial`). Si vierge,
   créer une partition GPT Linux et la formater en ext4 dans l'environnement de
   maintenance habituel, après vérification du périphérique et des sauvegardes.
   **Ce formatage est séparé et destructif** ; System ne le fait jamais.
3. Créer `devices/board2-k0s.local.json` à partir **du même device base** en
   ajoutant `appStorage: {"uuid":"…","partuuid":"…","serial":"…"}`. Conserver
   MAC, interface, mémoire, `rootUUID`, clés autorisées et politique réseau.
   Depuis le secours RAM, initialiser **uniquement le layout** sur l'ext4 vide
   (ou constater un layout déjà prêt). Ce helper refuse les disques non vides
   étrangers, les collisions et les identités différentes. Réarmer le boot sain
   comme décrit dans [le manuel](operations.md) avant l'OTA.

```bash
nvme=(python3 -m tools.pvbuild app-storage-init --device devices/board2-k0s.local.json
      --partition /dev/nvme0n1p1 "${conn[@]}")
"${nvme[@]}"         # vérification, montage temporaire en lecture seule
"${nvme[@]}" --apply  # marqueur et perm/k0s/{data,workloads,access,log}, aucun mkfs
```

### Préparer la cible

Assembler la **cible**, avec le Core exact de la base. Appliquer les mêmes
overrides Core qu'à l'installation (RAM, SSH, NTP). Les digests des objets
`_config/core` et la clé d'hôte existante sont conservés ; l'outil ajoute la
vue `/k0s-access` en lecture seule et conserve les entrées des autres applis.
Depuis `operator/` du kit, utiliser `../base-platform/components/bsp` et
`../base-platform/components/core` à la place de `dist/bsp` et `dist/core`.

```bash
python3 -m tools.pvbuild fetch-component --reference "$K0S_REF" --output dist/k0s
python3 -m tools.pvbuild assemble --profile k0s --bsp dist/bsp --core dist/core \
  --k0s dist/k0s --override compositions/overrides/generations-v2.json \
  --output dist/board2-k0s-platform
GEN=$("${ss[@]}" 'cat /proc/cmdline' | tr ' ' '\n' | sed -n 's/^ventuno_generation=//p')
CHANGE=dist/board2-add-k0s
python3 -m tools.pvbuild add-k0s --installed-state "$INSTALLED" \
  --bundle dist/board2-k0s-platform --device devices/board2-k0s.local.json \
  --installation "$OUT/installation" --expected-generation "$GEN" \
  --revision locals/add-k0s-1 --grub-modules artifacts/grub-tools/usr/lib/grub/arm64-efi \
  --output "$CHANGE"
```

Le fichier `update/manifest.json` lie install ID, état de départ, révision,
génération, partitions et empreintes. L'initramfs de la candidate comprend le
contrôle du NVMe au boot ; une seule révision applicative ne pourrait pas
ajouter ce montage avant Pantavisor. Le nouveau rootfs du serveur est un objet,
**le store existant n'est pas copié dans le paquet**.

### Déposer et activer

Attendre la stabilité de la base ; confirmer l'espace du store, de p71 et de
l'ESP pour les payloads supplémentaires. Déposer puis redémarrer :

```bash
python3 -m tools.pvbuild generation-update --package "$CHANGE/update" \
  "${conn[@]}" --output "$CHANGE/staged.json"
# Vérifier status=staged et la génération attendue, puis UNE commande :
"${ss[@]}" 'pvcontrol cmd reboot'
```

Après reconnexion : comparer `pv_rev` et `ventuno_generation` au manifeste,
retrouver `/data`, `applications_ready=1`, les deux conteneurs `READY`,
l'heure synchronisée et le budget réarmé. Attendre `/readyz` et un nœud
`Ready`, tester DNS/Service/PVC ; redémarrer normalement et relire le même
témoin sur le PVC via le Service. Ne retenir `CHANGE/state` comme nouveau
`INSTALLED` qu'après confirmation. Voir le [guide du serveur k0s](https://github.com/tdesaules/pantavisor-k0s/blob/main/docs/integration.md).

Si une révision applicative intermédiaire a été activée sans reboot et que
`pv_rev` dans `/proc/cmdline` diffère de la révision active, effectuer et
vérifier son reboot normal avant de préparer une autre génération.

## Autres applications et remplacement de Core/k0s

Un export `pantavisor-app-v1` sans besoin hôte spécial peut être ajouté à une
révision existante. Voir le [contrat producteur](develop-component.md).
Un remplacement de Core ou k0s exige le descripteur **précédemment installé**,
le même template LXC et le même `runtime.json`. Si l'ABI, les montages, les
services ou le schéma des données changent, préparer la migration correspondante
dans System ; ne pas contourner le refus. L'empreinte du rootfs doit changer.

```bash
# Exemple : mise à jour du Core, dist/core est son ancien export exact.
CHANGE=dist/board2-core-next
REV=locals/core-next-1
python3 -m tools.pvbuild component-revision --installed-state "$INSTALLED" \
  --component dist/core-next --previous-component dist/core --revision "$REV" \
  --output "$CHANGE"
# Pour une NOUVELLE app : --component dist/sensor, sans --previous-component.
python3 -m tools.pvbuild revision-stage --package "$CHANGE/update" "${conn[@]}"
"${ss[@]}" "pvcontrol cmd run $REV"
"${ss[@]}" "pvcontrol steps show-progress $REV"
```

Préparation : l'état courant est copié, les objets intacts sont référencés par
SHA et seul le delta est transféré. Pas de changement dans `bsp/*`. Staging :
`pvcontrol objects put` et `steps put` ; pas de reboot ni activation implicite.
La phase `run` appartient à Pantavisor (ne pas sélectionner à froid un trail
`NEW` non matérialisé). En cas de perte de SSH, observer révision, progression,
objectifs et données avant une autre commande. `ERROR` suivi du retour exact
à l'ancienne révision est une preuve de rollback ; une restauration manuelle
n'en est pas une. Ne jamais effacer les anciens volumes pour « corriger » un
échec de readiness. Vérifier la réversibilité des données *avant* un downgrade.
