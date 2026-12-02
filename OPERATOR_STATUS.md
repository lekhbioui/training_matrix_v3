Gestion Actif / Inactif
======================

- Appliquer la nouvelle migration `matrix.0055_employee_is_active` lors de la
  mise en service. Tous les opérateurs existants restent actifs par défaut.
  Les anciennes migrations ne changent pas.
- La liste RH propose les filtres Actifs, Inactifs et Tous. Les membres du
  groupe RH et les superadministrateurs peuvent désactiver et réactiver
  uniquement par POST avec CSRF. L'admin propose les mêmes actions autorisées.
- Les opérateurs sont des fiches sans compte de connexion. Leur statut ne
  modifie aucun compte Django, aucune permission ni aucune session. Les comptes
  RH, chefs d'équipe et administrateurs conservent leur gestion indépendante,
  même si un ancien profil `Employee` leur est lié.
- Les affectations d'un inactif sont verrouillées dans les formulaires RH,
  l'admin, le modèle et les mises à jour ORM : ligne, responsable, lignes de
  visibilité et lien de compte. Réactiver la fiche avant de les modifier.
- Départ et retour conservent le même identifiant, matricule, responsable,
  lignes, formations, qualifications, documents, transferts et historiques.
  Aucune date ni règle de validité des qualifications n'est réinitialisée.
- Les listes et statistiques opérationnelles utilisent les actifs. Les pages
  d'historique restent accessibles selon les permissions existantes. Le manager
  `Employee.objects` reste volontairement non filtré ; `active_objects` sert
  aux opérations et sélections.
- Les demandes en attente restent conservées. Leur approbation est bloquée
  pendant l'inactivité ; le retour ne les approuve pas automatiquement.
- Le statut est en lecture seule dans le serializer et les formulaires admin.
  L'API ne permet plus la suppression d'un opérateur. Les suppressions ORM,
  y compris par queryset, sont également bloquées pour conserver l'historique.
- Les inscriptions et imports vérifient les matricules existants, y compris
  inactifs. Un import de formation visant un inactif est refusé ; la commande
  CSV ignore sa ligne avec un message. Réactiver explicitement avant import.

Validation sans accès à la base existante
----------------------------------------

Les tests peuvent être lancés avec les paramètres Django habituels. Pour une
isolation supplémentaire, remplacer `settings.DATABASES['default']['NAME']`
par `':memory:'` et `OPTIONS` par `{}` avant `django.setup()`, puis appeler
`call_command('test', 'matrix', interactive=False)`. Utiliser un répertoire
temporaire pour `MEDIA_ROOT` et le backend email `locmem`.

Fichiers concernés
------------------

`matrix/models.py`, `views.py`, `views_matrix.py`, `forms.py`, `serializers.py`,
`admin.py`, `urls.py`, `signals.py`, `resources.py`,
`services_employee_status.py`, `services_training_approval.py`,
`services_requalification.py`, `management/commands/import_matrix.py`,
`templates/matrix/employee_list_rh.html`,
`migrations/0055_employee_is_active.py`, `test_employee_status.py`.

Correction ciblée : les mêmes fichiers de modèle, formulaires, admin, vues,
signaux, service et template RH sont renforcés ; les nouveaux tests sont dans
`matrix/test_employee_status_security.py`. Aucun changement de schéma ni de
migration ancienne n'est nécessaire. La synchronisation ajoutée avec les comptes
Django a été retirée, ainsi que la révocation des sessions et les contrôles de
réactivation de compte dans l'interface opérateur.

Les tests de `matrix/test_employee_status_security.py` couvrent le verrouillage
des affectations et l'indépendance des comptes et sessions Django. Ils utilisent
SQLite en mémoire et des médias temporaires ; la base existante et les migrations
ne sont pas modifiées. Les six échecs préexistants mentionnés ci-dessous restent
hors du périmètre de cette simplification.

Validation de la simplification : 198 tests ciblés réussis. Les empreintes
SHA-256 de la base SQLite existante et de tous les fichiers de migration sont
identiques avant et après les tests.

Validation effectuée : 184 tests ciblés réussis, contrôles Django réussis,
aucune migration manquante détectée. Une exécution complète a également révélé
six échecs déjà présents, reproduits avec les sources d'origine : cinq concernent
les vues des plans de formation et un concerne un libellé de validation du niveau L.
Aucune migration n'a été appliquée à la base existante.

Administration Django des opérateurs
------------------------------------

- Seuls les superadministrateurs peuvent créer ou modifier une fiche dans
  `EmployeeAdmin`, ou utiliser ses actions. Les permissions Django ordinaires
  `change_employee` ne donnent pas ce droit. Les écrans métier RH conservent
  leurs permissions existantes.
- Les informations personnelles des actifs et inactifs restent modifiables.
  Les affectations et le lien utilisateur d'un inactif restent verrouillés :
  réactiver d'abord la fiche, puis modifier ces relations.
- Le champ Actif du formulaire est une commande séparée du modèle. Après
  sauvegarde de la fiche et du ManyToMany, seul `services_employee_status.py`
  persiste le changement. Aucun compte ni aucune session Django ne change.
- L'inline des profils dans l'admin utilisateur est consultatif, avec un lien
  vers la fiche complète. Il ne constitue pas un second chemin d'écriture.
- `forms_employee_admin.py` valide les matricules et le chef sélectionné.
  `services_employee_admin.py` partage le transfert entre la fiche Employee et
  `LineTransferAdmin`, sous transaction et avec contrôle de la fiche courante.
  Le chef est choisi explicitement ; aucun premier chef n'est affecté par défaut.
- Un transfert ajoute son historique et les entrées manquantes de la nouvelle
  ligne, sans supprimer ou modifier les formations et qualifications antérieures.
  Les transferts passés sont consultables, sans modification ni suppression dans
  cet admin. Les anciens transferts des autres écrans ne sont pas réécrits.
- La synchronisation des lignes de visibilité intervient après le ManyToMany :
  la ligne principale reste visible, ainsi que l'ancienne ligne formée lors d'un
  transfert. Les autres choix explicites du superadministrateur sont conservés.
- L'édition rapide des affectations en liste, la liaison automatique par nom et
  la création automatique de comptes sont retirées des actions exposées. La
  sélection explicite d'un compte existant reste disponible sur la fiche active.
- Aucune modification de modèle ou de migration n'est nécessaire. Les tests
  utilisent une base SQLite isolée ; les empreintes de la base existante et des
  migrations sont contrôlées avant et après leur exécution.

Fichiers de cette correction : `matrix/admin.py`,
`matrix/forms_employee_admin.py`, `matrix/services_employee_admin.py`,
`matrix/test_employee_admin.py`, `matrix/test_employee_status.py`,
`matrix/test_employee_status_security.py` et ce document.

Validation finale de l'admin : 212 tests fonctionnels réussis en mémoire,
plus le test concurrent réussi séparément sur un fichier SQLite temporaire.
Les 15 nouveaux tests admin couvrent les permissions, les modifications,
le statut, les transferts, l'inline et la conservation des historiques.
