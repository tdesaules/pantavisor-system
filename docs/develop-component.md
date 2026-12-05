# Développer une image système Pantavisor

Un producteur possède son userspace et son interface ; System possède la carte,
les privilèges, la composition et la révision. Un pod déployé **dans** k0s relève
de Kubernetes et n'a besoin d'aucune révision Pantavisor. Pour un service système,
prendre `pantavisor-k0s` comme exemple de séparation, pas comme modèle de privilèges.
Une [base de travail `sensor`](https://github.com/tdesaules/skills/tree/main/pantavisor/assets/sensor)
regroupe deux recettes Yocto, un service et son contrat LXC. Elle s'adapte dans
le nouveau dépôt producteur.

## Producteur indépendant

1. Créer un dépôt avec `VERSION`, `LICENSE`, `services/`, `config/`, `runtime/`,
   `kas/`, une couche sous `build/meta-<nom>/`, un exporteur, un smoke test et
   des tests. La recette du service installe un entrypoint qui supervise son
   enfant, traite SIGTERM et rend ses erreurs observables ; la recette image
   fixe l'architecture ARM64 et inclut `init.lxc.static` et ses dépendances.
   Épingler sources et binaires par version et SHA. Le service ne doit ni
   choisir `mmcblk0p71`, ni formater le stockage au démarrage.
2. Décrire le runtime dans `runtime/contract.json` et `runtime/lxc.conf.in`.
   Pour une app simple nommée `sensor`, exemple de contrat consommé par
   `component-revision` :

```json
{
  "schema": 1,
  "id": "pantavisor-app-v1",
  "architecture": "arm64",
  "entrypoint": ["/usr/sbin/init.lxc.static", "--name", "sensor", "--", "/usr/bin/sensor"],
  "requires": [],
  "provides": [],
  "configuration": [],
  "persistentTargets": ["/data"]
}
```

Extrait de template LXC pour ce profil (substitution `${name}` uniquement) :

```ini
lxc.uts.name = ${name}
lxc.init.cmd = /usr/sbin/init.lxc.static --name ${name} -- /usr/bin/sensor
lxc.rootfs.path = overlay:/volumes/${name}/root.squashfs:/volumes/${name}/lxc-overlay/upper
lxc.mount.auto = proc:mixed sys:ro cgroup:ro
lxc.autodev = 1
lxc.signal.halt = SIGTERM
lxc.net.0.type = empty
lxc.cap.drop = sys_module sys_rawio sys_boot sys_time
lxc.cgroup2.memory.max = 134217728
lxc.mount.entry = /volumes/${name}/data data none bind,create=dir 0 0
```

La recette crée `/data` dans le rootfs. Si aucun volume n'est nécessaire,
omettre le bind et utiliser `persistentTargets: []`. Le template est du code
de déploiement **de confiance** : relire chaque montage et capacité. System
génère le groupe `app-sensor`, rôle `nobody`, objectif `STARTED`, overlay par
boot et volume permanent si demandé. `STARTED` prouve le lancement, pas la
fonction applicative : prévoir une sonde qui exerce réellement le service.

### Export et test

1. Exporter le **composant** public, pas seulement une image `FROM scratch`.
   Suivre le contrat [schema 2](components.md) : `component.json` avec nom
   `sensor`, `kind=rootfs`, version, architecture, `runtimeABI`, `rootfsSha256`,
   `provides/requires`, provenance et inventaire (taille/SHA-256 de chaque
   fichier). Livrer `rootfs.squashfs`, `rootfs.tar.gz`, `runtime.json`,
   `lxc.conf.in`, `packages.manifest`, `sbom.spdx.tar.zst`, `build-provenance.json`.
   L'exporteur k0s (`build/package.py`) montre comment lier les sorties KAS aux
   sources et refuser les identifiants dans le rootfs. Adapter le nom de recette,
   les contrôles binaires, les versions et le contrat, pas seulement le tag OCI.
2. Vérifier en isolation : tests producteur, build réel, exécution de l'entrypoint
   ARM64 et de ses dépendances depuis le SquashFS avec QEMU utilisateur. Depuis
   System : `python3 -m tools.pvbuild verify dist/sensor`, puis
   `component-revision` et `revision-stage` selon [le parcours applicatif](postinstall.md).
   Qualifier démarrage, arrêt, relecture des données après reboot et échec
   contrôlé sur VM avant la carte. Une version SemVer ne garantit pas la
   compatibilité des données d'un downgrade.

## Quand écrire un adaptateur System

k0s n'est **pas** une app simple : heure avant PKI, cgroups v2 délégués, réseau
hôte, conteneurs imbriqués, bind mounts NVMe, plafond mémoire dépendant de la RAM,
API/nœud Ready, clients d'administration dans Core. Pour une nouvelle image avec
des besoins comparables :

- versionner une ABI dédiée dans le producteur et ses `requires/provides` ;
- implémenter dans System la couche de composition, la compatibilité dans
  `components.py`/`model.py`, le rendu de paramètres privés et les hooks de boot
  nécessaires ; ajouter une migration additive et ses tests dans `postinstall.py` ;
- négocier la readiness par une capacité BSP si nécessaire. Pour k0s, ne pas
  remonter `pv-ctrl` déjà injecté ; un signal provenant d'un sous-cgroup doit
  rester attribué au composant parent, sans obtenir le rôle `mgmt` de Core ;
- ajouter une sonde fonctionnelle et prouver le rollback/persistance sur le même
  artefact. Un tar OCI n'est pas un adaptateur, et un port matériel nouveau n'est
  pas qualifié parce que le service fonctionne sur QEMU.
