# Mise à jour BSP/ESP : protocole A/B et limite du boot v1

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
marqueur. Son exécution ARM64 avec un payload Linux générationnel et la migration
matérielle restent à qualifier avant toute activation.

## Intégration restant à qualifier

- Dispatcher EFI stable reconnu par le firmware, capable de lire le sélecteur v2.
- Adaptation de GRUB, du bootstrap et du guard aux chemins générationnels.
- Verrouillage exclusif et contrôle UUID/identité des montages dans l'updater réel.
- Migration explicite v1 → v2 sans remplacer le store ni les données applicatives.
- Budget d'essai/confirmation et rollback automatique sur échec de santé.
- Coupure QEMU puis carte à chaque frontière d'écriture, notamment sur FAT.

**La mise à jour atomique de la carte reste non qualifiée.** Le contrat v1 reste
inchangé jusqu'à validation complète de cette chaîne.
