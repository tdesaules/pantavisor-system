# Frontières et contrat des artefacts

## Propriété

- **Core** possède ses services, clients Kubernetes inclus, recettes, image et contrat.
- **k0s** possède son serveur, sa configuration Kubernetes et son contrat.
- **System** possède le BSP, les volumes physiques, les budgets, la composition,
  la récupération et le rendu des paramètres privés.

System consomme des exports, jamais les sources ou modules Python des deux autres
projets. Les petits exporteurs de chaque producteur utilisent les outils natifs
et le même format déclaré ; aucun framework de build central ni quatrième dépôt
n'est requis. Chaque producteur peut être construit depuis un checkout isolé.

## `component.json`, schéma 2

Un composant rootfs fournit au minimum :

```text
component.json
runtime.json
lxc.conf.in
rootfs.squashfs
rootfs.tar.gz
packages.manifest
sbom.spdx.tar.zst
build-provenance.json
```

Le schéma machine est [`schemas/component.schema.json`](../schemas/component.schema.json).
Le descripteur déclare nom, version propre, architecture, ABI, capacités,
provenance et inventaire des fichiers avec tailles et SHA-256. Son propre digest
est calculé sur les octets de `component.json`. Il ne dépend pas de l'emplacement
du répertoire. Core fournit aussi `core-release.json`.

Les ABI initiales sont `pantavisor-core-v1` et `pantavisor-k0s-v1`. Une image OCI
contient le même userspace ; l'artefact de fichiers fournit en plus les informations
nécessaires à l'assemblage Pantavisor/LXC. Le digest d'un manifeste OCI et celui
de `component.json` désignent des objets différents.

Après installation, `component-revision` accepte également `pantavisor-app-v1`
pour une application simple. Ce chemin part du snapshot installé et n'ajoute
aucun profil usine ; voir [le guide producteur](develop-component.md).

Le BSP utilise aussi le schéma 2, avec `kind: bsp`, son contrat de boot et son
inventaire : noyau, initramfs, archive vendor sélectionnée, notices et SBOM.

## Composition et versions

System vérifie les empreintes, refuse les fichiers supplémentaires et les liens
symboliques dans les exports, puis contrôle architecture, ABI et capacités.
Les deux profils utilisent le même composant `core`, qui doit déclarer
`kubernetes-clients`. Seul le profil k0s ajoute le serveur Kubernetes.
Si son contrat annonce `readinessSignal` de type `pantavisor-ready-v1` avec un
délai de 900 secondes, System exige `READY` pour le groupe et le conteneur k0s,
active `K0S_PANTAVISOR_READY=1` et utilise le socket déjà injecté par Pantavisor,
sans montage LXC supplémentaire. Le rôle `nobody` est conservé. Les anciens exports sans ce contrat restent
en `STARTED` et nécessitent un contrôle externe de la santé Kubernetes.
Le moniteur du BSP expose séparément `ready` (Core de gestion disponible) et
`applications_ready` (tous les objectifs de conteneurs atteints). Le watchdog de
l'hôte protège la gestion ; Pantavisor applique les délais et le rollback des
applications. La confirmation d'une génération BSP v2 exige les deux
indicateurs, pas seulement `ready`. Cette séparation nécessite un BSP construit
avec le nouveau moniteur, pas le seul remplacement du rootfs k0s.
La capacité BSP `kubernetes-readiness-v1`, requise par le nouveau composant k0s,
lie cette séparation de santé à la correction d'identité des sous-cgroups.
L'assembleur refuse donc de combiner ce composant avec un ancien BSP ne déclarant
pas cette capacité. Le signal reste attribué au conteneur parent, même lorsque
le processus appelant se trouve dans `k0s/k0s-system` ; un sous-cgroup nommé
`core` ne reçoit jamais l'identité ni les droits du vrai Core.
Les champs `requires` et `provides` doivent correspondre au contrat runtime.
System refuse une exigence absente de l'union des capacités BSP/composants.
Ces déclarations de capacités ne remplacent pas la qualification fonctionnelle
du noyau et des montages.

Il n'exige pas l'égalité des versions ou commits. Une plateforme System 0.2.0
peut utiliser un Core 0.8.1 et une intégration k0s 0.3.0 si leurs contrats restent
compatibles. La version amont de k0s est encore un autre champ.

Le `bundle.json` assemblé contient les composants, leurs digests, versions et
provenances originales. Il porte la version System. Les chemins des entrées
locales ne sont pas enregistrés comme identité des composants.

## Contrat runtime

Les templates LXC sont livrés par les producteurs. System y injecte les budgets,
les sources de montages et les paramètres de la carte. Les services reçoivent :

- Core : `/etc/pantavisor/network.conf`, `/etc/pantavisor/time.conf`, `/data`,
  l'API de gestion et le contrôle hôte sur `/run/platform` ;
- k0s : `/etc/pantavisor/k0s.env`, les volumes persistants et le signal d'heure
  sur `/clock-status/time-ready` ;
- Core peut lire `/k0s-access/admin.conf` sans posséder les
  données internes du serveur.

Le secours System conserve son propre réseau et ses binaires dans l'initramfs.
Il n'a pas besoin de démarrer Core ou k0s. Les identifiants de disques et détails
de l'eMMC/NVMe appartiennent exclusivement à System et aux paramètres privés.

## Publication

Les workflows manuels construisent à froid et publient les images OCI et les
composants ORAS après validation. Voir [automation.md](automation.md).
Aucun tag ou digest de publication fictif n'est utilisé comme pin.
Les dépendances amont existantes restent verrouillées par leurs vrais commits
et checksums. Les métadonnées `source.dirty` signalent les builds locaux non committés.
