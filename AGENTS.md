# Travailler dans Pantavisor System

- Lire `docs/factory-install.md`, `docs/postinstall.md`, `docs/components.md` et
  `docs/updates.md` selon la tâche. La référence est `tools/pvbuild/`, appelé
  par `python3 -m tools.pvbuild` depuis la racine.
- System construit le BSP et rend les compositions. Consommer les exports Core/k0s
  vérifiés, jamais leurs sources via import ou chemin voisin obligatoire.
  Distinguer digest ORAS, descripteur, SHA du rootfs, révision et génération EFI.
- L'usine est `base` **Core seul**, sans serveur, NVMe, cluster ou modèle.
  Exiger v2 explicitement. Les compositions v1 gardent leur comportement. Flash :
  seulement p71 puis p69 en secours, relecture après écriture ; pas d'EDL,
  de NVRAM ou de GPT implicites.
- L'état installé est la base de l'ajout, pas un nouveau store : conserver
  clé SSH, accès opérateur, objets, configuration locale et données. Schéma 2
  simple : `pantavisor-app-v1` ; ABI spécialisée : adaptateur explicite.
  Core seul est `mgmt`. Pour k0s, ne pas confondre API joignable, nœud Ready
  et Service/PVC fonctionnel. Respecter l'ordre de confirmation et les
  checkpoints ext4 ; un `sync` seul ne prouve pas la vue pré-boot de GRUB.
- Vérifier avec `task check`, fixtures dédiées, `integration` ou `factory_probe`
  selon le chemin modifié. Tester les échecs (identité, corruption, disque monté,
  reprise). Ne pas utiliser une carte de production comme fixture.
- `artifacts/`, `dist/`, `devices/*.local.json`, sauvegardes GPT/images et EFI
  rendues peuvent contenir clés privées, kubeconfigs et données ; ne publier
  que composants publics/rapports expurgés. Séparer build, tests locaux, QEMU,
  matériel et publication dans le compte rendu.
- `.github/workflows/main.yml` provient du catalogue github-actions ; conserver
  le contrat à six jobs, les secrets App et les tags `v<VERSION>`. Travailler
  sur `main`, commits locaux par intention avec raison ; le propriétaire pousse.
