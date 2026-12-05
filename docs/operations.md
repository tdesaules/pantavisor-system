# Exploiter un système Pantavisor

System est l'hôte (PID 1, BSP, noyau, génération, watchdog). La connexion
SSH normale arrive **dans Core**, le conteneur de gestion. `k0s`, s'il est
installé, est un autre conteneur LXC ; ses pods Kubernetes sont encore une
autre couche. Une image OCI destinée à un pod n'est pas un composant System.

## Accès et inventaire

Pour une installation neuve suivre [le flash usine](factory-install.md).
Conserver hors carte : clé opérateur, clé d'hôte publique vérifiée, bundle verrouillé,
rendu privé de chaque révision effectivement activée, descripteur d'installation
et dernier reçu d'opération. Le reçu de staging ne prouve pas l'activation.
En cas de changement DHCP, mettre à jour l'adresse et l'association à la **même**
clé d'hôte vérifiée. Le secours et Core ne doivent pas être confondus.

```bash
# Sur le poste ; HOST, PORT, KEY, KH proviennent de l'installation.
ssh -F /dev/null -p "$PORT" -i "$KEY" -o BatchMode=yes -o IdentitiesOnly=yes \
  -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KH" "root@$HOST"
```

```sh
# Dans Core
cat /proc/cmdline /proc/sys/kernel/random/boot_id /proc/uptime
cat /pantavisor/device-meta/pantavisor.revision
pvcontrol steps ls
pvcontrol containers ls
cat /trial-status/health.status /trial-status/guard.status
cat /boot-state/boot-budget /boot-state/grubenv
cat /run/platform/time-ready
df -k /data /boot-state
```

`ventuno_install`, `ventuno_generation` et `pv_rev` identifient le boot.
Comparer aux valeurs attendues (pas seulement un SSH qui répond).
`/boot-state` est le **sous-répertoire state**, en lecture seule. Pas de sélecteur
ni de journaux hôtes à cet endroit. Le boot ID observé dans Core n'est pas une
clé de recherche fiable pour les fichiers de logs du gardien ; utiliser génération
et révision. La première révision provisionnée peut ne pas avoir d'historique `DONE`.
`READY` pour Core signifie réseau de gestion prêt ; l'heure a son marqueur séparé.
`ready=1` protège la gestion, `applications_ready=1` agrège les objectifs déclarés,
pas les tests fonctionnels de chaque application.

## Administrer sans remplacer le store

`/data` dans Core est **son** volume permanent dans le store eMMC. Le NVMe
optionnel contient les données des applications qui s'y lient explicitement.
Un changement de génération BSP n'est ni un nouveau store ni une sauvegarde.
Mesurer séparément espace libre du store, de p71, de l'ESP et du NVMe.
Ne pas effacer d'objets par SHA à la main : plusieurs révisions peuvent partager
un inode. Ne jamais archiver l'EFI active, précédente ou de secours comme simple
nettoyage. Pour changer le serveur ou Core suivre [les révisions](postinstall.md).

```sh
# Si k0s a été installé
export KUBECONFIG=/k0s-access/admin.conf
kubectl --request-timeout=8s get --raw=/readyz
kubectl get nodes -o wide
kubectl get pods,svc,pvc -A
cat /k0s-access/status /k0s-access/resources.status
tail -80 /k0s-access/service.log
```

Le kubeconfig est privé. Tester aussi le trafic DNS/Service entre pods et relire
un **témoin écrit avant** le changement sur un PVC. Un pod `Running` ou un nœud
`Ready` ne prouve pas que le controller-manager réconcilie les EndpointSlices.

### Redémarrage, observation et retour au secours

Attendre l'heure synchronisée, des réponses récentes du gardien, les applications
à leur objectif et la fin de la fenêtre de stabilité (pour l'OTA, au moins 140 s ;
au laboratoire on attend ≥145 s et `ventuno_boots=0`). Écrire un témoin dans
`/data` avant l'essai. `pvcontrol cmd reboot` demande le redémarrage normal.
Une déconnexion/expiration SSH ne signifie pas que la commande a échoué.
Réobserver **sans la renvoyer** : boot ID différent, bonne révision/génération,
état exact, Core accessible et données relues. `diagnostics --help` décrit
l'échantillonnage SSH en lecture seule. Garder les sorties privées.

Pour demander explicitement le secours depuis Core :

```sh
printf 'recovery\n' > /run/platform/next && pvcontrol cmd reboot
```

Dans le secours, `test -f /run/ventuno-recovery`. Vérifier CID/UUID avec
`blkid`, `/proc/partitions` et `/proc/mounts`. Il ne monte pas automatiquement
les volumes. Pour recueillir les preuves, monter **la bonne** p71 en
`ro,noload` sur `/mnt/pv-system` et lire `boot/pantavisor/install-id`, `logs/`,
`ab-{selector,selected,trial,control}.env` et `state/{grubenv,boot-budget}`.
Le sélecteur et les budgets sont des blocs GRUB de 1024 octets : ne pas les
réécrire par `echo`. `ro,noload` peut montrer un état antérieur si le journal
n'a pas été rejoué ; conserver l'image avant réparation.

Pour **sortir d'une inspection normale**, uniquement si l'installation, la
génération confirmée et `pv_rev` correspondent au dernier reçu sain, et
`ab_pending` est vide :

```sh
# Dans le secours v2 de cette installation, après démontage de la vue ro.
mount -t ext4 /dev/mmcblk0p71 /mnt/pv-system
/usr/sbin/ventuno-bootctl stable && /usr/sbin/ventuno-bootctl arm &&
  sync && umount /mnt/pv-system && reboot -f
```

En présence d'une tentative en cours, ne pas la confirmer depuis le secours.
La politique d'essai consomme le budget avant le boot, le gardien confirme la
bonne identité après preuve de santé et checkpoint ext4. Une demande de secours
opérateur, l'échec d'une application et celui du bootstrap ont trois chemins
distincts. Si le réseau ne revient pas, conserver la chronologie, lire les
journaux depuis le secours/console, puis restaurer la **paire** EFI/état saine
selon le reçu ou la sauvegarde ; ne pas enchaîner des resets qui épuisent le budget.

## Sauvegarde, restauration et décision de mise en service

1. Hors carte, conserver l'inventaire de partitions (tailles, UUID, PARTUUID,
   CID, série NVMe), les clés, la configuration, les empreintes des composants,
   l'install ID et le couple génération/révision. Distinguer les secrets des
   rapports publiables.
2. Arrêter proprement les écritures en passant au secours, laisser les partitions
   démontées. Sauvegarder GPT eMMC/NVMe, ESP entière, ext4 système **avec
   `pvstore.ext4`**, et ext4 applicatif. Par exemple, depuis un environnement de
   maintenance avec `partclone.ext4`, exporter en mode clone (`-c -s PARTITION
   -o -`) vers un fichier sur le poste, vérifier code de sortie de chaque étage,
   taille et SHA-256. Pour une ESP brute utiliser une lecture intégrale du
   périphérique identifié. Ces sauvegardes OS ne reconstruisent pas les
   partitions Qualcomm d'une eMMC vierge.
3. Vérifier la décompression et restaurer **dans des fichiers neufs** de taille
   correcte. `partclone.restore -s - -O COPIE` attend une image Partclone ;
   ne pas ajouter `-r`. Exécuter `fsck.fat -n` sur l'ESP et `e2fsck -fn` sur
   les copies ext4 démontées, y compris le store extrait. Relire le sélecteur,
   les sommes noyau/initramfs/EFI, l'état `.pvr/json`, les témoins Core/PVC.
4. Pour une preuve matérielle, restaurer sur une carte et un NVMe de test,
   **réseau isolé** (mêmes clés, PKI et UID après clonage). Démarrer, vérifier
   le nouveau boot ID, la santé et le contenu du PVC **via le Service**. Un
   hash correct, un `fsck` ou une VM ne démontre pas ce démarrage physique.
5. Pour une installation usine vide, tester plutôt flash, boot à froid sans
   NVMe, reboot, secours sans p71, ajout du NVMe/k0s sans reflash, mise à jour
   saine et repli autonome sans intervention. En cas de coupure réelle, noter
   exactement la frontière (après `sync`, après sélection durable, ou pendant
   écriture) : ces tests ne sont pas interchangeables.

La [chronologie des essais](updates.md) distingue les succès physiques, la
restauration sur fichiers et le blocage avant Linux dont le retour autonome n'a
pas été démontré lors du dernier essai OTA. Garder le secours indépendant et
le moyen de récupération constructeur après installation.
