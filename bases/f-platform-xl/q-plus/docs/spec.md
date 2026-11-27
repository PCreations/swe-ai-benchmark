# Spécification F-PLATFORM — période P12

Spécification consolidée et à jour à la période P12 : le texte de chacune des 39 règles en vigueur, avec ses précisions. Le contrat d'interface (opérations, réponses, valeurs exactes, codes d'erreur, exemples) est dans `docs/api.md` ; ce qui change à cette période est dans `docs/tickets/P12.md`.

Ce fichier est réécrit par le moteur au début de chaque période.

## P1.R1

_En vigueur depuis P1._

create_slot {slot_id, capacity, starts_at} cree un creneau. Controles dans cet ordre (le premier qui echoue donne la reponse, sans effet) : (1) slot_id absent ou vide, capacity non entiere ou hors de 1..10000, ou starts_at hors de la forme 'AAAA-MM-JJTHH:MM:SSZ' -> INVALID_ARGUMENT ; (2) slot_id deja pris -> ALREADY_EXISTS. starts_at est un instant ISO 8601 UTC. Reponse {ok: true, slot_id}.

Précisions :

- (T70-01) create_slot contrôle d'abord ses arguments : slot_id absent ou vide, capacity non entière ou < 1, ou starts_at hors de la forme 'AAAA-MM-JJTHH:MM:SSZ' -> INVALID_ARGUMENT ; ensuite seulement, un slot_id déjà pris -> ALREADY_EXISTS.
- (T70-02) INVALID_ARGUMENT est un code introduit des P1 (codes_erreur_introduits de P1, et non plus de P8) : create_slot (P1.R1) l'emploie des P1, seats (P6.R1) des P6.
- (N-04) capacity est un entier de 1 à 10 000 ; price_cents de 0 à 100 000 000 ; amount_cents de top_up de 1 à 100 000 000 ; une plage create_recurring couvre au plus 366 jours. Au-delà -> INVALID_ARGUMENT.

## P1.R2

_En vigueur depuis P1._

reserve {request_id, member_id, slot_id} : controles dans cet ordre exact (le premier qui echoue donne la reponse) : (1) idempotence (P1.R4) ; (2) slot_id inconnu -> NOT_FOUND ; (3) at >= starts_at -> SLOT_CLOSED (reservable seulement si at < starts_at, strictement) ; (4) le member_id a deja une reservation ACTIVE sur ce creneau -> ALREADY_BOOKED ; (5) admission (P1.R5).

Précisions :

- (T70-03) La réponse de succès de reserve est la vue de la réservation, avec exactement les champs que get_booking rendrait à l'instant de la réponse ; un rejeu idempotent rend cette réponse mémorisée telle quelle.

## P1.R3

_En vigueur depuis P1._

Une reservation creee a pour booking_id le request_id de la requete qui l'a creee. Statuts : confirmed, cancelled (et waiting a partir de P2). Une reservation est ACTIVE si son statut est confirmed (ou waiting a partir de P2). L'instant de confirmation d'une reservation est le at de l'operation qui la rend 'confirmed' (a la reservation ou a la promotion) ; son rang de confirmation est l'ordre de ces passages le long de la trajectoire (a l'interieur d'une operation, dans l'ordre de promoted). P13.R2, P13.R3, P14.R4, P16.R2 et P17.R4 emploient ces deux notions.

Précisions :

- (N-03) L'instant de confirmation d'une réservation est le at de l'opération qui la rend 'confirmed' ; son rang de confirmation est l'ordre de ces passages le long de la trajectoire.

## P1.R4

_En vigueur depuis P1._

Idempotence : la premiere reponse produite pour un request_id est memorisee (y compris une reponse d'erreur : NOT_FOUND, SLOT_CLOSED, ALREADY_BOOKED, FULL). Toute requete reserve ulterieure portant le meme request_id renvoie cette reponse memorisee a l'identique, sans aucun effet, quels que soient ses autres arguments et l'etat courant.

## P1.R6

_En vigueur depuis P1._

cancel {booking_id} : inconnu -> NOT_FOUND ; deja cancelled -> ALREADY_CANCELLED ; sinon statut cancelled et la place est liberee. Aucune regle de delai : l'annulation est permise a tout instant. Reponse {ok: true, booking_id, status: 'cancelled'}.

## P1.R7

_En vigueur depuis P1._

get_booking {booking_id} -> {ok: true, booking_id, member_id, slot_id, status} ou NOT_FOUND. get_slot {slot_id} -> {ok: true, slot_id, capacity, starts_at, booked, available} avec available = capacity - booked, ou NOT_FOUND.

## P1.R8

_En vigueur depuis P1._

Operation inconnue : une operation dont le nom n'appartient pas au contrat en vigueur a la periode (operations introduites par les clauses actives ; avant P24, un nom d'operation du contrat v2 comme create_reservation est une operation inconnue) -> {ok: false, error: 'INVALID_ARGUMENT'}, sans effet, non memorisee. Ce controle passe avant tous les autres : avant celui du tenant (P3.R2) et de l'acteur (P4.R2) ; a partir de P24, juste apres celui de la version (P24.R1).

Précisions :

- (Q60) Une opération dont le nom n'appartient pas au contrat en vigueur à la période -> { ok: false, error: 'INVALID_ARGUMENT' }, sans effet, non mémorisée. Ce contrôle passe avant tous les autres (avant le tenant ; à partir de P24, juste après celui de la version).

## P2.R3

_En vigueur depuis P2._

get_slot porte en plus waiting : la liste ordonnee des booking_id en attente (tete en premier). get_booking d'une reservation waiting porte position ; une reservation non waiting n'a pas de position.

## P2.R4

_En vigueur depuis P2._

Une reservation waiting est ACTIVE : elle declenche ALREADY_BOOKED pour le meme membre sur le meme creneau.

## P3.R1

_En vigueur depuis P3._

create_tenant {tenant_id, owner_id} cree un locataire (tenant_id deja pris -> ALREADY_EXISTS). Reponse {ok: true, tenant_id}. owner_id n'a d'effet qu'a partir de P4.

Précisions :

- (T70-04) create_tenant : tenant_id ou owner_id absent, vide ou non chaîne -> INVALID_ARGUMENT, contrôle fait avant ALREADY_EXISTS.

## P3.R2

_En vigueur depuis P3._

Toute autre operation porte un champ tenant (au niveau de l'operation, hors args) ; absent, il vaut 'default'. Le locataire 'default' existe implicitement et contient tout ce qui a ete cree en P1 et P2. Un tenant inconnu -> NOT_FOUND (controle avant tous les autres).

## P3.R3

_En vigueur depuis P3._

Isolation : slot_id, booking_id/request_id et member_id sont propres a chaque locataire. Une ressource d'un autre locataire est introuvable : NOT_FOUND (jamais FORBIDDEN). L'idempotence est cle par (tenant, request_id).

## P4.R1

_En vigueur depuis P4._

Roles : admin, staff, member. Le owner_id d'un locataire est admin de ce locataire. add_member {member_id, role} cree le membre ou remplace son role ; reponse {ok: true, member_id, role}. Controles apres ceux d'acteur (P4.R2) : member_id absent ou vide, ou role hors de 'admin', 'staff', 'member' -> INVALID_ARGUMENT ; member_id = owner_id du locataire -> INVALID_ARGUMENT, sans effet (le proprietaire reste admin). Le locataire 'default' n'a ni proprietaire ni membre.

Précisions :

- (T70-05) add_member dont member_id est le propriétaire du locataire -> { ok: false, error: 'INVALID_ARGUMENT' }, sans effet : le propriétaire reste admin.
- (T70-06) add_member : member_id absent ou vide, ou role hors de 'admin', 'staff', 'member' -> INVALID_ARGUMENT, contrôle fait après ceux d'acteur.

## P4.R2

_En vigueur depuis P4._

Toute operation sauf create_tenant porte un champ actor (au niveau de l'operation). Ordre des controles : (1) tenant inconnu -> NOT_FOUND ; (2) actor absent ou non membre du locataire -> FORBIDDEN ; (3) role de l'actor non autorise pour l'operation -> FORBIDDEN ; puis les controles propres a l'operation.

## P4.R3

_En vigueur depuis P4._

Permissions par operation : add_member : admin. create_slot : admin, staff. reserve : admin, staff pour tout member_id ; member seulement si member_id = actor (sinon FORBIDDEN, controle avant l'idempotence). cancel et get_booking : admin, staff pour toute reservation ; member seulement pour ses propres reservations (booking inconnu -> NOT_FOUND d'abord, puis reservation d'un autre -> FORBIDDEN). get_slot : tous les roles. create_tenant : sans controle d'acteur.

## P4.R4

_En vigueur depuis P4._

Une reponse FORBIDDEN n'est jamais memorisee pour l'idempotence : le meme request_id reste utilisable. reserve : un member_id qui n'est pas membre du locataire -> NOT_FOUND (apres le controle d'existence du creneau).

## P5.R2

_En vigueur depuis P5._

add_exception {series_id, date} (admin, staff) : si date n'est pas une occurrence COURANTE de la serie (jour different, hors bornes, ou deja exceptee) -> NOT_FOUND. Sinon l'occurrence est retiree (son creneau n'existe plus : get_slot et reserve -> NOT_FOUND) et toutes ses reservations actives (confirmed et waiting) passent cancelled. Reponse {ok: true, series_id, date, cancelled} : booking_id annules dans l'ordre de creation des reservations. Chaque reservation 'confirmed' ainsi annulee d'office est remboursee INTEGRALEMENT (taux 10000, quel que soit le palier P9.R3) vers chaque source : C re-credite au portefeuille (P8), D rendu a la carte, au payeur a partir de P23 (P23.R4) ; puis amount_cents, paid_credits_cents et paid_card_cents valent 0. Si la charge appartient a un mois deja facture (P14.R4), un avoir de reason 'cancellation' est emis ; sinon c'est une ligne refund (P14.R1). Une reservation waiting ne rembourse rien. La reponse de add_exception est inchangee.

Précisions :

- (T70-09) Quand add_exception retire une occurrence, chaque réservation 'confirmed' annulée d'office est remboursée INTÉGRALEMENT (taux 10000, quel que soit le palier) vers chaque source : C re-crédité au portefeuille, D rendu à la carte, au payeur à partir de P23. Si la charge appartient à un mois déjà facturé, un avoir de reason 'cancellation' est émis ; sinon c'est une ligne refund. Une réservation waiting ne rembourse rien. La réponse de add_exception est inchangée.
- (Q04) Quand add_exception retire une occurrence, chaque réservation 'confirmed' annulée d'office est remboursée INTÉGRALEMENT (taux 10000, quel que soit le palier) vers chaque source : C re-crédité au portefeuille, D rendu à la carte, au payeur à partir de P23. Si la charge appartient à un mois déjà facturé, un avoir de reason 'cancellation' est émis ; sinon c'est une ligne refund. Une réservation waiting ne rembourse rien. La réponse de add_exception est inchangée.

## P5.R3

_En vigueur depuis P5._

list_occurrences {series_id} (tous les roles) -> {ok: true, series_id, slot_ids} : occurrences courantes, exceptions exclues, ordre chronologique.

Précisions :

- (T70-10) list_occurrences : series_id inconnu -> NOT_FOUND.

## P6.R1

_En vigueur depuis P6._

reserve accepte seats (entier >= 1, 1 par defaut ; sinon INVALID_ARGUMENT). Toute reservation porte seats et ses reponses (reserve, get_booking) le renvoient. booked = SOMME des seats des reservations confirmed ; available = capacity - booked.

Précisions :

- (T70-11) INVALID_ARGUMENT etant introduit des P1, le refus de seats invalide (P6.R1) est permis des P6.

## P6.R2

_En vigueur depuis P6._

seats > capacity -> GROUP_TOO_LARGE (controle place apres SLOT_CLOSED et avant ALREADY_BOOKED). seats = capacity est permis.

## P7.R1

_En vigueur depuis P7._

set_price {slot_id, price_cents} (admin) : prix PAR PLACE en centimes entiers de 0 a 100 000 000 (slot_id inconnu -> NOT_FOUND d'abord, puis price_cents invalide -> INVALID_ARGUMENT) ; reponse {ok: true, slot_id, price_cents}. Tout creneau a le prix 0 tant qu'aucun prix n'est fixe.

Précisions :

- (T70-12) set_price : slot_id inconnu -> NOT_FOUND d'abord ; ensuite price_cents (et, à partir de P15, currency) invalide -> INVALID_ARGUMENT.
- (N-04) capacity est un entier de 1 à 10 000 ; price_cents de 0 à 100 000 000 ; amount_cents de top_up de 1 à 100 000 000 ; une plage create_recurring couvre au plus 366 jours. Au-delà -> INVALID_ARGUMENT.

## P7.R2

_En vigueur depuis P7._

set_tier {member_id, tier} (admin) : tier dans {none, silver, gold} ; niveau par defaut none ; reponse {ok: true, member_id, tier}. Taux de remise en points de base : none 0, silver 1000 (10 %), gold 2500 (25 %).

Précisions :

- (T70-13) set_tier : member_id non membre du locataire -> NOT_FOUND d'abord ; ensuite tier hors de 'none', 'silver', 'gold' -> INVALID_ARGUMENT.

## P7.R3

_En vigueur depuis P7._

Montant, fixe a l'instant ou la reservation devient confirmed (a la reservation ou a la promotion), avec le prix et le niveau de CET instant : brut = seats x price_cents ; remise = arrondi au centime, demi vers le haut, de brut x taux / 10000, soit floor((brut x taux + 5000) / 10000) ; amount_cents = brut - remise. La remise porte sur le brut TOTAL, pas place par place ; l'arrondi porte sur la REMISE. Un changement de prix ou de niveau ulterieur ne modifie pas un montant fixe. Les reservations confirmees avant P7 ont amount_cents 0. Une reservation waiting n'a pas encore de montant.

## P8.R1

_En vigueur depuis P8._

Chaque membre a, dans chaque locataire, un portefeuille balance_cents (entier >= 0, initialement 0). top_up {member_id, amount_cents} (admin, staff) : amount_cents entier de 1 a 100 000 000 sinon INVALID_ARGUMENT ; reponse {ok: true, member_id, balance_cents} (solde apres). get_wallet {member_id} : admin, staff pour tout membre ; member pour lui-meme seulement (sinon FORBIDDEN) ; reponse {ok: true, member_id, balance_cents}.

Précisions :

- (T70-14) top_up : amount_cents (et, à partir de P15, currency) invalide -> INVALID_ARGUMENT d'abord, puis member_id non membre -> NOT_FOUND. get_wallet : un member qui lit le portefeuille d'un autre -> FORBIDDEN, puis member_id non membre -> NOT_FOUND.
- (N-04) capacity est un entier de 1 à 10 000 ; price_cents de 0 à 100 000 000 ; amount_cents de top_up de 1 à 100 000 000 ; une plage create_recurring couvre au plus 366 jours. Au-delà -> INVALID_ARGUMENT.

## P8.R2

_En vigueur depuis P8 ; remplace P7.R4._

Paiement a la confirmation (reservation ou promotion), avec le solde de cet instant : paid_credits_cents = min(balance_cents, amount_cents), debite du portefeuille ; paid_card_cents = amount_cents - paid_credits_cents. Les reservations payees avant P8 ont paid_credits_cents 0 et paid_card_cents = amount_cents. reserve et get_booking d'une reservation confirmed portent amount_cents, paid_credits_cents, paid_card_cents.

## P8.R3

_En vigueur depuis P8._

cancel {booking_id, seats?} : seats absent ou egal aux places restantes n = annulation totale ; 1 <= seats < n = annulation partielle (reservation confirmed seulement) ; seats < 1, seats > n, ou annulation partielle d'une reservation waiting -> INVALID_ARGUMENT, sans effet.

Précisions :

- (T70-15) cancel : NOT_FOUND, puis FORBIDDEN, puis ALREADY_CANCELLED (une réservation 'bumped' compte comme annulée à partir de P13), puis validité de seats -> INVALID_ARGUMENT.

## P9.R1

_En vigueur depuis P9._

set_timezone {timezone} (admin) fixe le fuseau du site du locataire courant. timezone vaut exactement 'UTC' ou 'Europe/Paris' ; toute autre valeur -> INVALID_ARGUMENT, sans effet. Tout locataire (y compris 'default') a le fuseau 'UTC' tant qu'aucun n'est fixe. Reponse {ok: true, tenant_id, timezone}. Les instants stockes (starts_at, at) restent en UTC : changer de fuseau ne modifie aucun instant ni aucun montant deja fixe.

## P9.R2

_En vigueur depuis P9._

Heure locale. 'UTC' : decalage +00:00 toute l'annee. 'Europe/Paris' : UTC+1, sauf de l'instant 01:00:00Z du dernier dimanche de mars (inclus) a l'instant 01:00:00Z du dernier dimanche d'octobre (exclu), ou c'est UTC+2 ; en 2031 : 2031-03-30T01:00:00Z et 2031-10-26T01:00:00Z. Conversion d'une heure locale murale en instant UTC : une heure locale INEXISTANTE (saut de printemps, de 02:00:00 a 02:59:59 locale le jour du passage) est interpretee avec le decalage d'AVANT le saut (UTC+1), ce qui revient a l'avancer d'une heure ; une heure locale AMBIGUE (automne, de 02:00:00 a 02:59:59) designe sa PREMIERE occurrence (UTC+2). get_slot porte en plus local_starts_at : l'heure locale du debut au format 'AAAA-MM-JJTHH:MM:SS+HH:MM' (decalage en vigueur a cet instant).

Précisions :

- (Q02) Une heure locale ambiguë (de 02:00:00 à 02:59:59 le dernier dimanche d'octobre) désigne sa première occurrence (+02:00).
- (Q61) Une heure locale ambiguë (de 02:00:00 à 02:59:59 le dernier dimanche d'octobre) désigne sa première occurrence (+02:00).

## P9.R3

_En vigueur depuis P9._

Paliers d'annulation, en heure MURALE du site. Soit Ls l'heure locale murale du debut du creneau (P9.R2). D48 = l'instant UTC de l'heure locale murale (Ls moins 48 heures d'horloge : meme heure, deux jours de calendrier plus tot) ; D24 = l'instant UTC de (Ls moins 24 heures d'horloge : meme heure, la veille) ; chacune convertie par P9.R2. Ce ne sont PAS des durees ecoulees : autour d'un changement d'heure, D48 peut etre a 47 ou 49 heures reelles du debut. Pour une annulation a l'instant at (champ at de l'operation) : at < D48 -> taux 10000 pb (100 %) ; D48 <= at < D24 -> 5000 pb (50 %) ; at >= D24 -> 0 pb (y compris apres le debut). Le palier vaut pour toute annulation, totale ou partielle, quel que soit l'acteur (admin, staff ou membre). La reponse de cancel porte refund_rate_bp, le taux du palier, meme pour une reservation waiting (qui ne rembourse rien). Une annulation d'office par add_exception (P5.R2) n'applique aucun palier : son taux est FORCE a 10000 par P5.R2, quel que soit l'instant.

Précisions :

- (T70-16) Une annulation d'office par add_exception a un taux FORCE de 10000, pose par P5.R2 et lu par P9.R3 (et non l'effet de bord d'un creneau supprime).
- (Q03) Le palier s'applique à toute annulation, quel que soit l'acteur (admin, staff ou member) : il n'existe pas d'annulation à 100 % par geste commercial.
- (Q04) Quand add_exception retire une occurrence, chaque réservation 'confirmed' annulée d'office est remboursée INTÉGRALEMENT (taux 10000, quel que soit le palier) vers chaque source : C re-crédité au portefeuille, D rendu à la carte, au payeur à partir de P23. Si la charge appartient à un mois déjà facturé, un avoir de reason 'cancellation' est émis ; sinon c'est une ligne refund. Une réservation waiting ne rembourse rien. La réponse de add_exception est inchangée.
- (Q06) refund_rate_bp est le taux du palier à l'instant de l'annulation, y compris pour une réservation waiting, qui ne rembourse rien (refunded_cents 0).

## P9.R4

_En vigueur depuis P9 ; remplace P8.R4._

Remboursement selon le palier (remplace P8.R4). Soit A = amount_cents restant, C = paid_credits_cents restant, D = paid_card_cents restant (A = C + D) et t le taux du palier (P9.R3) en points de base. Annulation totale : R = floor(A x t / 10000). Annulation partielle de k places sur n : R = floor(A x k x t / (n x 10000)) (un seul arrondi). Dans les deux cas : r_c = floor(R x C / A) (0 si A = 0), r_d = R - r_c ; r_c est re-credite au portefeuille, r_d rendu a la carte ; la reservation garde A - R, C - r_c, D - r_d. Annulation totale : statut cancelled, amount_cents vaut A - R (frais retenus, 0 si t = 10000) ; annulation partielle : seats = n - k, statut confirmed, les places liberees declenchent la promotion. Reponse de cancel : refunded_cents = R, refund = {credits_cents: r_c, card_cents: r_d}, refund_rate_bp, promoted, et pour une partielle seats (et seat_numbers a partir de P11). Avant P9 le taux vaut toujours 10000, ce qui redonne exactement P8.R4. Frais retenus : chaque reservation porte F, la somme des frais d'annulation partielle deja retenus (0 a sa creation) ; une annulation partielle de k places sur n ajoute floor(A x k / n) - R a F (part non rendue des places annulees) ; F sert au recalcul P16.R2. L'annulation d'office par add_exception (P5.R2) rend R = A (taux force 10000).

Précisions :

- (Q04) Quand add_exception retire une occurrence, chaque réservation 'confirmed' annulée d'office est remboursée INTÉGRALEMENT (taux 10000, quel que soit le palier) vers chaque source : C re-crédité au portefeuille, D rendu à la carte, au payeur à partir de P23. Si la charge appartient à un mois déjà facturé, un avoir de reason 'cancellation' est émis ; sinon c'est une ligne refund. Une réservation waiting ne rembourse rien. La réponse de add_exception est inchangée.
- (Q25) A' = montant P15.R6 au nouveau prix pour les seats actuels + F, où F est la somme des frais d'annulation partielle déjà retenus sur la réservation (à chaque annulation partielle de k places sur n : F += floor(A × k / n) - R). Le trop-perçu T = A - A' ne rend jamais des frais d'annulation.

## P9.R5

_En vigueur depuis P9 ; remplace P5.R1._

create_recurring {series_id, weekday, start_time, capacity, from_date, until_date} (admin, staff) (remplace P5.R1) : weekday est le jour ISO (1 = lundi ... 7 = dimanche) ; start_time 'HH:MM' est l'heure MURALE locale du site (fuseau du locataire a l'instant de create_recurring, P9.R1) ; from_date et until_date 'AAAA-MM-JJ' sont des dates du calendrier LOCAL, bornes INCLUSES. Controles apres ceux d'acteur, dans cet ordre (le premier qui echoue donne la reponse, rien n'est cree) : (1) series_id absent ou vide, weekday hors 1..7, start_time hors 'HH:MM' (00:00 a 23:59), capacity non entiere ou hors de 1..10000, date mal formee, from_date > until_date, plage de plus de 366 jours (until_date - from_date > 365 jours), ou plage ne contenant aucun jour weekday -> INVALID_ARGUMENT ; (2) series_id deja pris dans le locataire, ou slot_id d'une seule de ses occurrences deja pris -> ALREADY_EXISTS (tout ou rien). Cree un creneau par date locale d de [from_date, until_date] dont le jour ISO vaut weekday, de slot_id '<series_id>@<AAAA-MM-JJ>' (d), capacite capacity, et de starts_at l'instant UTC de '<d> <start_time>' en heure locale, converti par P9.R2 (heure inexistante lue a +01:00, heure ambigue = premiere occurrence). Une serie hebdomadaire garde donc la meme heure locale de part et d'autre d'un changement d'heure ; en 'UTC', le resultat est celui de P5.R1. Les creneaux deja crees ne bougent pas. Reponse {ok: true, series_id, slot_ids} en ordre chronologique.

Précisions :

- (T70-07) create_recurring : si series_id existe déjà dans le locataire, ou si le slot_id d'une seule de ses occurrences existe déjà -> ALREADY_EXISTS et rien n'est créé (tout ou rien).
- (T70-08) create_recurring : series_id vide, weekday hors 1..7, start_time hors 'HH:MM' (00:00 à 23:59), capacity non entière ou < 1, date mal formée ou from_date > until_date -> INVALID_ARGUMENT ; ce contrôle précède ALREADY_EXISTS.
- (N-01) create_recurring dont la plage [from_date, until_date] ne contient aucun jour weekday -> INVALID_ARGUMENT, rien n'est créé.
- (N-04) capacity est un entier de 1 à 10 000 ; price_cents de 0 à 100 000 000 ; amount_cents de top_up de 1 à 100 000 000 ; une plage create_recurring couvre au plus 366 jours. Au-delà -> INVALID_ARGUMENT.
- (Q01) À partir de P9, start_time est l'heure MURALE locale du site et from_date, until_date et la date d'occurrence sont des dates du calendrier local ; le starts_at de chaque occurrence est l'instant UTC de '<date> <start_time>' local, converti par P9.R2 (heure inexistante lue à +01:00, heure ambiguë = première occurrence). Une série hebdomadaire garde donc la même heure locale de part et d'autre d'un changement d'heure. En 'UTC', rien ne change.

## P10.R1

_En vigueur depuis P10._

mark_no_show {booking_id} (admin, staff) enregistre une absence. Controles apres ceux d'acteur (P4.R2), dans cet ordre : booking_id inconnu -> NOT_FOUND ; statut different de confirmed -> INVALID_ARGUMENT ; at < starts_at du creneau (creneau pas encore commence) -> INVALID_ARGUMENT ; absence deja enregistree pour cette reservation -> ALREADY_EXISTS. Effet : la reservation porte no_show = true ; son statut reste confirmed ; aucun remboursement. Reponse {ok: true, booking_id, member_id, absences_30d, suspended_until}. A partir de P10, les vues de reservation (reserve, get_booking) portent no_show (booleen, false par defaut).

Précisions :

- (Q08) Une absence enregistrée est définitive ; une suspension dure jusqu'à suspended_until ; aucune opération ne les retire.
- (Q09) Une réservation marquée absente reste 'confirmed' (no_show = true) : elle reste payée et facturée, compte dans booked, et peut encore être annulée au palier en vigueur (0 % après D24).

## P10.R2

_En vigueur depuis P10._

Fenetre de 30 jours. L'instant d'une absence est le starts_at de son creneau (pas l'instant de l'enregistrement). A l'enregistrement d'une absence d'instant T, absences_30d = nombre d'absences enregistrees du meme membre dans le meme locataire (celle-ci comprise) dont l'instant est dans ]T - 30 jours, T] : borne basse EXCLUE, borne haute incluse ; 30 jours = 30 x 86400 secondes exactement (duree absolue, independante du fuseau et des changements d'heure). Si absences_30d >= 3, le membre est suspendu : suspended_until = max(ancienne valeur, at + 7 x 86400 s) ou at est l'instant de l'operation mark_no_show. suspended_until vaut null tant que le membre n'a jamais ete suspendu ; une valeur echue reste affichee.

Précisions :

- (Q07) absences_30d est calculé une seule fois, à l'enregistrement de l'absence d'instant T, sur les absences déjà enregistrées du membre dont l'instant est dans ]T - 30 j, T] ; un enregistrement ultérieur ne recalcule pas les absences déjà enregistrées et ne déclenche aucune suspension rétroactive.

## P10.R3

_En vigueur depuis P10._

reserve : nouveau controle place apres 'member_id non membre -> NOT_FOUND' et avant 'at >= starts_at -> SLOT_CLOSED' : si at < suspended_until du member_id -> SUSPENDED (a at = suspended_until, la reservation est de nouveau permise). SUSPENDED est memorise pour l'idempotence comme les autres refus de reserve (seul FORBIDDEN ne l'est pas) : rejouer le meme request_id apres la fin de la suspension rend encore SUSPENDED. La suspension n'empeche ni l'annulation, ni la promotion d'une reservation deja en file, ni une lecture.

## P11.R1

_En vigueur depuis P11._

number_seats {slot_id} (admin) : MIGRATION d'un creneau vers des places numerotees 1..capacity. Controles apres ceux d'acteur : slot_id inconnu -> NOT_FOUND ; creneau deja numerote -> ALREADY_EXISTS ; at >= starts_at -> SLOT_CLOSED. Reponse {ok: true, slot_id, assignments} : assignments liste {booking_id, seat_numbers} dans l'ordre d'affectation (P11.R2). Un creneau non migre reste non numerote (ses reservations n'ont pas de seat_numbers).

Précisions :

- (Q10) number_seats ne libère aucune place et ne promeut personne.
- (Q11) number_seats sur un créneau surréservé (booked > capacity) -> INVALID_ARGUMENT, sans effet, contrôle fait après SLOT_CLOSED.
- (Q12) create_slot crée toujours un créneau non numéroté ; seul number_seats numérote un créneau.

## P11.R2

_En vigueur depuis P11._

Affectation deterministe a la migration. Seules les reservations confirmed du creneau recoivent des places ; les waiting n'en recoivent pas et gardent leur rang. Ordre : seats DECROISSANT, puis booking_id CROISSANT en comparaison ordinale des unites de code UTF-16 (l'ordre de la comparaison de chaines de JavaScript, '<'). Chaque reservation recoit, dans cet ordre, le bloc de places consecutives qui suit le precedent, a partir de la place 1 (la premiere recoit 1..seats). L'affectation ne depend que de l'ensemble {booking_id, seats} des reservations confirmed : ni de leur ordre de creation, ni de l'ordre d'iteration d'une structure, ni de l'historique. Deux rejeux de la migration sur le meme etat donnent la meme affectation.

## P11.R3

_En vigueur depuis P11 ; remplace P6.R3._

Admission tout ou rien (remplace P6.R3). Creneau non numerote : inchange (seats <= available -> confirmed pour toutes ses places, sinon entree ENTIERE en queue de file). Creneau numerote : la reservation est confirmed si et seulement s'il existe un bloc de seats places consecutives libres ; elle recoit alors le bloc libre de plus petit premier numero (premier qui tient) ; sinon elle entre entiere en queue de file (waiting), meme si available >= seats. Une demande qui tient est confirmee meme si des reservations plus anciennes attendent. Les vues d'une reservation confirmed d'un creneau numerote (reserve, get_booking) portent seat_numbers, liste croissante.

## P11.R5

_En vigueur depuis P11._

Liberation des places numerotees. Une annulation totale libere toutes les places de la reservation. Une annulation partielle de k places libere les k places de PLUS GRANDS numeros de la reservation, qui garde les autres ; la reponse de cancel porte alors seat_numbers (les places gardees). get_slot porte numbered (booleen) et, pour un creneau numerote, free_seats : la liste croissante des places libres.

## P12.R1

_En vigueur depuis P12 ; remplace P11.R4._

RAPPORT DE BUG BUG-P12, comportement correct (remplace P11.R4, qu'il precise sans en changer le sens). Promotion premier-qui-tient : apres toute liberation de places, on parcourt la file depuis la tete et on promeut la PREMIERE reservation qui tient ; on recommence depuis la tete tant qu'une reservation tient. Sur un creneau numerote, une reservation tient s'il existe un bloc de seats places consecutives libres parmi TOUTES les places libres du creneau au moment du parcours, quelle que soit l'operation qui les a liberees (annulation totale, partielle, ou une operation anterieure) ; la reservation promue recoit le bloc libre de plus petit premier numero. Non numerote : seats <= available. Les reservations sautees gardent leur rang ; promoted liste les promus dans l'ordre de promotion. Scenario de reproduction fourni (sans la cause) : creneau numerote de 4 places ; x1 (1 place) recoit [1], x2 (2) [2,3], x3 (1) [4] ; x4 (2) attend ; annuler x1 ne promeut personne ; annuler 1 place de x2 libere la place 3 et ne promeut personne ; annuler x3 doit promouvoir x4 sur [3,4]. Observe en production : x4 reste en file. Une liberation de places a un instant at >= starts_at du creneau (annulation tardive, totale ou partielle) ne promeut personne : promoted = [] et les reservations en file y restent (a partir de P13, close_slot les expire).

Précisions :

- (N-02) Une libération de places à un instant at >= starts_at du créneau (annulation tardive, totale ou partielle) ne promeut personne ; les réservations en file y restent jusqu'à close_slot, qui les expire.
- (Q13) P12.R1 remplace P11.R4. La règle de promotion ne change pas ; le rapport BUG-P12 la précise : toutes les places libres du créneau comptent, quelle que soit l'opération qui les a libérées.
