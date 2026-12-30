"""Builds the trial bench page (one HTML file, data embedded) from the ticket results.
usage: python3 -m tbench.page <out.html>"""
import os
import json
import sys
import time
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get('BENCH_DATA', '/home/user/bench-data')) / 'tb'
PLAN = ['N-r1', 'M-r1']
STEPS = 140

INCIDENTS = [
    "Premier lancement invalide : le juge ne copiait pas le fichier de préparation commun aux scénarios, toute la suite plantait au chargement. Chaînes relancées de zéro (≈ 29 $ perdus) ; le juge refuse désormais une suite qui ne se charge pas.",
    "Applications jugées restées en vie après un arrêt, qui répondaient à la place de la bonne : le juge refuse un port occupé et libère le port à l'arrêt. Jugements concernés refaits, livraisons gardées.",
    "Redémarrages répétés du conteneur : chaque redémarrage rejoue la session en cours. Les chaînes reprennent là où elles en étaient.",
    "À partir de T016 (Méthode) et T013 (Sans méthode) : l'appel (second pilote neutre) n'a plus lieu qu'aux rapports QA, pour diviser le temps de jugement. Les défauts mesurés entre deux rapports peuvent contenir de faux échecs.",
    "Deux erreurs d'authentification de l'API (401) sur des sessions du juge (Sans méthode, T018 et T024) : chaîne relancée, sans effet sur les résultats.",
    "T020 Méthode : l'application ne démarrait plus (commande d'amorçage cassée par l'agent) ; 133 scénarios en échec d'un coup, corrigé au premier tour QA. Le rapport QA donne désormais un seul défaut avec le journal du build.",
    "Faux défauts du juge de T017 à T019 (Méthode) : le pilote neutre relisait des tableaux entiers case par case et dépassait les délais à mesure que la base de test grossissait ; ces faux défauts ont été envoyés à l'agent au QA de T020. Pilote rejoué pour les deux chaînes à partir du rapport QA de T010, avec une règle de vitesse pour le pilote neutre, et un QA corrigé jusqu'au vert (10 tours au plus, puis alerte). Données d'avant archivées.",
    "Méthode, T012 : migration de base livrée qui ne s'applique pas sur une base neuve, application arrêtée ; le protocole ne le signalait qu'au QA de T020. Nouvelle règle pour les deux bras, comme une intégration continue : une application qui ne construit ou ne démarre pas est signalée tout de suite avec son journal, corrigée jusqu'à ce qu'elle démarre. Chaîne Méthode rejouée depuis T012 ; données d'avant archivées.",
    "Faux défaut du scénario T002 AC7 (« autre section », qui n'existe qu'à partir de T026) : jugé à partir de T026. Quelques tours de correction QA de T010 ont été payés pour lui.",
    "Méthode, T013 à T019 : le front appelait une route d'API qui n'existait pas, toutes les fiches soignant étaient cassées ; les tests ATDD, en mémoire avec un faux client d'API comme l'imposait la consigne, ne pouvaient pas le voir. Consigne corrigée (modèle à quatre couches : d'abord le canal en mémoire, puis les mêmes scénarios contre l'API réelle, serveur démarré sur une base neuve) et connexions locales autorisées dans les sessions des deux bras. Chaîne Méthode rejouée depuis T001 ; ancienne chaîne archivée.",
    "Faux défaut du scénario T012 AC10 (après rechargement, la création pouvait légitimement réapparaître vide) : scénario corrigé ; Sans méthode avait payé trois tours de correction QA de T020 pour lui.",
    "Faux défauts des scénarios T025 AC4 (après réinitialisation, l'écran de connexion était aussi une réponse valable) et T026 AC2 (titre mal échappé dans le registre) : scénarios corrigés ; Sans méthode avait payé des tours de correction QA pour eux.",
    "Méthode, QA de T020 (7 tours) : le pilote neutre a d'abord fait « fermer » avec le bouton Annuler, que le ticket T012 définit justement comme une sortie sans avertissement, puis a gardé « pas de contrôle de fermeture » alors que le produit l'avait ajouté. Six tours sur sept étaient fantômes (≈ 1,9 $ d'agent sur 2,3 $). Contrat précisé (« fermer » ne passe jamais par Annuler), le pilote neutre revérifie chaque fonctionnalité qu'il déclarait absente, et le pilote de la chaîne Méthode a été corrigé à la main sur ce point.",
    "Une troisième erreur 401 (Méthode, QA de T020) et un redémarrage du conteneur le 12/12 à 00h45 UTC : chaînes relancées, sans effet sur les résultats.",
    "Le 12/12 vers 03h50 UTC : le pilote neutre ne relance plus toute la suite (≈ 20 min à T032), seulement les scénarios en échec ; jugements en cours refaits, sans effet sur les bras.",
    "Méthode, T023 et T024 : les scénarios « accepter le consentement s'il est demandé » butaient sur la page de consentement provisoire de Méthode (le contenu n'arrive qu'avec T025) : 3 faux défauts silencieux, jamais envoyés à l'agent. Scénario corrigé : une porte qui n'offre encore rien ne bloque plus.",
    "Méthode, QA de T030 : le pilote neutre déclarait encore que la page organisation n'avait que General (T002 AC7) alors que Structures et Clinical trials existaient : défaut fantôme envoyé à l'agent au premier tour, pilote corrigé à la main, résolu au tour suivant.",
    "Méthode, T028 AC2 : le scénario change le statut catalogue d'un essai existant ; Méthode ne propose que la création. Le ticket ne dit pas explicitement que l'opération met à jour : cas limite laissé tel quel.",
    "Le 12/12 vers 11h30 UTC : l'appel déclenché par 3 nouvelles régressions comptait comme nouvelles celles déjà constatées au ticket précédent ; Sans méthode payait un second pilotage à chaque ticket depuis T032 (temps de jugement seulement). Corrigé.",
    "Méthode, T035 : le pilote neutre n'a pas trouvé les navigateurs et a modifié le pilote sans pouvoir tester ; les 2 échecs de T035 sont douteux. L'emplacement des navigateurs est désormais donné au pilote neutre.",
    "Méthode, T036, le 12/12 vers 15h50 UTC : une relance manuelle en double a coupé l'application pendant son jugement ; le juge a conclu « ne démarre pas » et lancé une session de correction chez l'agent, arrêtée au bout d'une minute sans commit. Jugement fantôme retiré, ticket rejugé, coût de cette session non compté.",
    "Sans méthode, QA de T040 : un défaut venait du juge (le bac à sable de la suite ne voyait pas le fichier de configuration que l'opération développeur documentée par l'agent modifie). Le banc monte désormais une copie de config/, prise du commit jugé, pour le produit et la suite ; chaque bac à sable a aussi son propre espace de processus.",
    "Limite de sécurité connue : le banc lance git add et git commit sur l'hôte dans le dépôt de l'agent, ce qui peut appliquer des filtres git que l'agent aurait déclarés.",
    "Prolongement T041–T140 : scénarios cachés écrits par lots de 10 pendant la course, figés pour le juge seulement une fois commités. Une vérification de refus faite par requête directe compte désormais comme réussie quand le produit n'offre pas du tout l'opération (rien ne peut alors faire ce qui doit être refusé) ; c'était un faux défaut de Méthode à T042.",
    "Le 13/12 vers 18h10 UTC : redémarrage du conteneur, chaînes relancées sans effet sur les résultats.",
    "Hypothèse du juge à partir de T050 : un SMS est attendu au numéro sous forme internationale (+336…). Le ticket dit seulement « à son numéro » ; Méthode l'envoyait au numéro tel que tapé et l'a corrigé au premier tour du QA de T050. Même règle pour les deux bras.",
    "QA de T050 : trois fautes du juge corrigées. M T051 (recherche lancée depuis une vue Patients vide) et N T050 AC5 (initiales « KR » refusées) avant d'atteindre un agent ; N T050 AC9 (le scénario vidait l'e-mail par une opération qu'aucun ticket ne fournit) est parti dans le premier tour de correction de N, avec deux vrais défauts, et disparaît au jugement suivant.",
    "Méthode, T061 : un scénario relançait la graine du produit, que le bac à sable de la suite ne peut pas exécuter (« spawnSync node ENOENT »). Les parties « relancer la graine » de T061, T068 et T089 sont marquées non observables ; le reste est jugé. Faux défaut jamais envoyé à l'agent.",
    "Méthode, T062 : le pilote neutre lisait la liste des sources de capteurs dans les fichiers compilés du produit, que la suite ne voit pas (5 faux échecs, jamais envoyés à l'agent). Règle ajoutée au DSL : un verbe ne lit jamais les fichiers du produit pendant la suite, il recopie au câblage ce dont il a besoin.",
    "Sans méthode, T066 AC2 : le juge supposait une opération qui recharge le référentiel des types d'événement à chaud. N le valide au démarrage (refus nommant le type, conforme au ticket), ce qui n'est pas observable de l'extérieur. Scénarios AC2 et AC3 rendus non observables quand l'opération est absente, avant tout rapport QA ; le défaut silencieux de N à T066 est une faute du juge.",
    "Redémarrages du conteneur le 14/12 vers 22h45, le 15/12 vers 4h15 et 5h55 UTC : chaînes relancées, sans effet sur les résultats.",
    "Sans méthode, T067 : le ticket permet d'ajouter des Program Templates « par une opération de provisionnement ou une seed ». N a choisi une commande (pnpm program:provision), que la suite jugée ne pouvait pas lancer : 7 faux échecs à T067, et une cascade prévue sur T078, T083, T084, T088 et T089. À partir du 15/12 vers 11h UTC, le juge offre un canal de commandes développeur (un script du package.json du produit, lancé dans le bac à sable du produit, contre l'instance jugée). Les deux bras y ont accès, le défaut silencieux de N à T067 est une faute du juge.",
    "T067 AC2, AC3 et AC6 : le juge lisait les dates d'un scénario par une opération de calcul que le ticket n'exige pas (le moteur et les demandes datées en sont exclus, ils viennent avec T079). M en expose une, N non. La partie calendrier de ces scénarios est non observable quand l'opération est absente ; la définition du Template reste jugée.",
    "Méthode, T081 AC3 (déploiement non ACTIVE) : le scénario vérifiait en plus que le patient ne suit aucun programme, alors que le ticket n'exige ici que le refus, et ce praticien ne voit plus le dossier. Ligne retirée avant le QA T090 ; le défaut silencieux de M à T081 est une faute du juge.",
    "Le 15/12 vers 18h45 UTC : les verbes de chargement par lot des deux pilotes n'attendaient que 1,5 s le lot suivant, trop peu sous la charge du juge en parallèle (T031 AC5 chez M, T032 AC4 chez N, échecs seulement en passe liée). Attentes relevées à 8 s dans les deux pilotes, à l'identique, sans changer ce qu'ils vérifient.",
    "Le 15/12 vers 20h05 UTC : un navigateur du juge tué par manque de mémoire (deux juges et un liant en parallèle, 16 Go). Le navigateur de la suite tourne désormais sans GPU, ce qui ne change rien à ce qui est vérifié.",
    "T014 AC6 (suppression d'un praticien dans chaque statut) : trois activations de compte et quatre suppressions dans le délai par défaut de 45 s ; sous charge, M dépasse (T081, T085). Délai porté à 120 s, comme les autres scénarios lourds.",
    "T085–T086 : les scénarios découpaient les messages reçus par fenêtres aux instants exacts où l'horloge de test est déplacée. Or cette horloge continue de tourner : un message causé par un déplacement est horodaté juste après et tombait dans la fenêtre suivante. Les vérifications « rien n'est envoyé » partant de T0 comptaient aussi l'invitation du patient. Les fenêtres sont désormais prises avec une marge de 60 s, et ignorent ce qui précède la mise en place du patient. Les 5 défauts silencieux de M à T086 (T085 AC2, T086 AC1, AC8, AC9 ×2) sont des fautes du juge.",
    "Méthode, T088 AC4 : le refus de M nomme la demande par l'identifiant du module (weight-check-…), le scénario attendait son nom (Weight check …). Le ticket ne fixe pas la forme : les deux sont acceptés. Le défaut silencieux de M à T088 AC4 est une faute du juge.",
    "T090 AC5 : le scénario ouvrait une fenêtre après son point de contrôle, ce que la grammaire de T067 interdit ; M la refusait à raison. Fenêtre réécrite (même jour, ouverture à 18:00), avant le rapport QA T090. T088 AC4 accepte aussi la clé du module. Le jugement QA T090 de M a été relancé pour que ces deux fautes n'atteignent pas l'agent.",
    "T090 AC2 : le scénario exigeait le message « monitoring is being computed » après l'ajout de l'événement. Le ticket le fait durer jusqu'à l'apparition des points de contrôle ; chez M le calcul est immédiat, donc aucun message, et M a usé trois rondes de correction sans pouvoir le reproduire. Le message n'est plus exigé, l'apparition des points de contrôle l'est toujours.",
    "Le 17/12 vers 6h10 UTC : le jugement QA T090 de N a dépassé la limite de 90 minutes par passe. Les attentes de fin de liste relevées à 8 s le 15/12 s'additionnaient quand un pilote parcourt une liste jusqu'au bout ; ramenées à 3 s dans les deux pilotes, limite d'une passe portée à 3 h. Un jugement terminé est désormais gardé sur disque et relu après un redémarrage du conteneur.",
    "Appel aussi déclenché hors rapport QA quand 3 régressions ou plus apparaissent d'un coup.",
    "Attentes du juge bornées (10 s par action, 45 s par scénario) à partir du 10/12 vers 13h40 UTC : un pilote cassé faisait durer une exécution plusieurs heures.",
    "Le 17/12 vers 18h UTC : un scénario réussi avec le pilote déjà lié puis perdu par le nouveau binding (timeouts, passe hors délai) comptait comme défaut du produit. Trois défauts fantômes (T010 AC5, T014 AC4, T043 AC2) ont atteint M en manche QA 8 de T090 ; chez N, la passe liée hors délai aurait signalé 556 régressions. Le juge crédite désormais tout scénario réussi en direct ; N relancé, M relancé au jugement de la manche 8.",
    "T092 AC3 et AC4 : les scénarios exigeaient de répondre au questionnaire, ce que le ticket renvoie à T094 et T095. Ils sont jugés à partir de T095 ; les deux défauts relevés chez N à T092 (le 18/12) ont été retirés.",
    "Le 18/12 : le conteneur redémarre toutes les 30 min à 3 h, plus vite qu'un jugement QA avec appel. Un jugement reprend désormais à sa dernière étape terminée (passe directe, binder), l'appel reprend la passe directe du premier jugement, et une chaîne seule répartit la suite sur 4 instances.",
    "Le 18/12 vers 14h20 UTC : les nouveaux scénarios de T093 puis T095 échouaient dans la passe liée sur un chargement de page au-delà de 15 s, tous sur une même instance bloquée (ceux de T093 passent au jugement suivant). Un scénario qui n'échoue que par dépassement de temps est désormais rejoué une fois, seul, sur une instance ; il compte comme réussi s'il y passe.",
    "T124 AC2, AC3, AC5, AC8 : l'horloge de test continue de tourner après un réglage et l'évaluation est asynchrone, donc un statut est posé quelques secondes après sa minute ; un décompte arrondi à la minute inférieure lisait 39 min pour 40, ce qui est correct. Lecture désormais faite trente secondes plus tard. AC8 refusait le texte « not billable time », qui respecte la règle. Défauts relevés chez N à T124 venus du juge ; oracle corrigé le 24/12 vers 21h45 UTC.",
    "T102 AC3 : la précondition exigeait un point de contrôle « complete » après la réponse à un seul des deux questionnaires qu'il porte ; selon T101 il reste « open » tant qu'un questionnaire dû est disponible. Le défaut relevé chez N de T102 à T110 (manche 4) venait du juge ; précondition corrigée le 21/12 vers 4h20 UTC.",
    "T110 (N), manches 4 et 5 : l'instance du shard le plus lourd (T084, T086, T088) s'est enlisée pendant la passe avec le driver rebranché (pages à plus de 7 s, délais dépassés). En manche 4, la limite de 3 h a coupé le shard et ses scénarios ont été jugés sur la passe directe. En manche 5, le shard enlisé a été arrêté à la main vers 13h15 UTC pour obtenir sans attendre ce même repli. Le seul échec restant, T084 AC3 (connexion coupée), part en appel sur des instances neuves.",
    "Depuis le 21/12 vers 20h10 UTC, chaque instance du produit est redémarrée sur la base telle que le seed l'a laissée (et sur config/ telle qu'elle était avant tout code du produit) juste avant la passe avec le driver rebranché : ce que la passe directe laisse derrière elle ne ralentit plus la seconde. T111 (N) a été rejugé ainsi, sans aucun délai dépassé.",
    "Depuis le 22/12 vers 23h40 UTC, le conteneur redémarrant environ toutes les heures et une passe complète du juge durant plus longtemps, chaque part de la passe (un shard) est gardée dès qu'elle finit : un redémarrage ne relance que les parts inachevées. T117 (N) a été jugé ainsi, après deux passes perdues.",
    "Le 28/12 vers 9h UTC : N s'arrête en alerte au QA de T130 après 10 tours de correction. Le nombre de défauts oscille d'un tour à l'autre (17, 10, 17, 9, 17, 9, 17, 9, 17 puis 10) : chaque correction en défait une autre. Les 10 défauts restants (T101, T109, T114, T120, T129, T130) sont tous des défauts du produit, vérifiés, aucun n'est une faute du juge.",
    "Le 28/12 vers 9h30 UTC, sur décision du propriétaire, les défauts du QA sont corrigés avant de continuer : N (T130) et M (T090) reçoivent 10 tours de correction de plus. Le rapport de correction liste aussi, désormais, les défauts des tours précédents déjà corrigés, à garder en état : l'agent ne voyait que les défauts du tour en cours, d'où l'oscillation de N. Même règle pour les deux chaînes et pour les QA suivants.",
    "Le 29/12 vers 5h50 UTC : M s'arrête de nouveau en alerte au QA de T090, après 20 tours de correction. Le seul défaut restant, T088 AC3, a échoué à l'identique aux 21 jugements : quand l'événement d'ancrage est avancé, M envoie encore les rappels prévus après la nouvelle fermeture. Le scénario suit le ticket et N le réussit ; c'est un défaut du produit.",
    "Le 29/12 vers 9h30 UTC, sur décision du propriétaire, les tours de correction d'un même rapport QA forment une seule conversation : chaque tour reprend la session du tour précédent, avec tout ce que l'agent a lu et tenté. Jusque-là chaque tour repartait d'une session vierge, et M a refait 20 fois la même fausse piste sur T088 AC3 (la fermeture n'est jamais calculée pour une fenêtre fermée par l'événement d'ancrage ; M corrigeait la coupure des rappels). Le premier tour repris d'un rapport déjà entamé reçoit le résumé des tours précédents (fichiers modifiés, défauts restants). Même règle pour N et M.",
    "Le 29/12 vers 10h45 UTC, sur décision du propriétaire, le rapport QA donne pour chaque défaut les étapes concrètes du scénario, comme un testeur dans un ticket de bug : ses commentaires et le libellé de chaque vérification, dans l'ordre, sans son code. Au tour 21, M n'arrivait plus à reproduire T088 AC3 et demandait la source du test : rien dans le ticket ni dans l'échec ne disait que la fenêtre se ferme sur l'événement d'ancrage, ni que la perfusion est déplacée. Même règle pour N et M.",
    "Le 29/12 vers 13h45 UTC : M passe le QA de T090 au vert, au tour 22, le premier tour avec les étapes du scénario dans le rapport et la conversation gardée entre les tours. Il a trouvé la cause de T088 AC3 (aucune date de fermeture calculée pour une fenêtre fermée par l'événement d'ancrage) et l'a corrigée dans program-schedule.ts. M reprend à T091.",
    "Le 30/12 vers 9h45 UTC, le conteneur du banc a été remplacé et son disque perdu : le code construit par les deux chaînes et leur état sont perdus, seuls les résultats par ticket déjà poussés restent. Sur décision du propriétaire, le banc s'arrête là : N à T129 (QA de T130 en cours, 7 défauts au tour 14), M à T099. Leçon : pousser aussi le code des chaînes à chaque ticket.",
]


def rows():
    out = []
    for p in sorted(DATA.glob('*/T*/result.json')):
        r = json.loads(p.read_text())
        rev = sum(v['usd'] for v in (r.get('reviews') or {}).values())
        revfix = (r.get('review_fix') or {}).get('usd', 0)
        qa = sum(f['usd'] for f in r.get('fixes', []))
        o, d = r['oracle'], r.get('oracle_delivery', r['oracle'])
        out.append({'chain': r['chain'], 'arm': r['arm'], 'rank': r['rank'], 'step': r['step'], 'usd': r['usd_total'], 'impl': r['impl']['usd'],
                    'revUsd': rev, 'revFixUsd': revfix, 'qaUsd': qa, 'fix': len(r.get('fixes', [])), 'judge': r['binder']['usd'],
                    'open': len(o['failed']), 'ko': not o.get('build_ok', True), 'delivered': len(d['failed']), 'newP': o['new_passed'], 'newT': o['new_total'],
                    'regP': o['regression_passed'], 'regT': o['regression_total'], 'prod': r['prod_lines_added'], 'test': r['test_lines_added']})
    return out


def titles():
    return {p.stem: p.read_text().splitlines()[0].split(': ', 1)[-1] for p in sorted((PKG / 'material' / 'tickets').glob('T*.md'))}


def changes():
    return [int(p.stem[1:]) for p in sorted((PKG / 'material' / 'tickets').glob('T*.md')) if 'Kind: change request' in p.read_text()[:400] and int(p.stem[1:]) <= STEPS]


if __name__ == '__main__':
    tpl = (PKG / 'tbench' / 'page.html').read_text()
    running = [[p.parent.name, p.name] for p in sorted(DATA.glob('*/T*')) if p.is_dir() and not (p / 'result.json').exists()]
    data = {'rows': rows(), 'titles': titles(), 'plan': PLAN, 'running': running, 'steps': STEPS, 'qa': list(range(10, STEPS + 1, 10)),
            'changes': changes(), 'incidents': INCIDENTS, 'updated': time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}
    Path(sys.argv[1]).write_text(tpl.replace('/*DATA*/null', json.dumps(data, ensure_ascii=False)))
    print('rows', len(data['rows']), 'changes', data['changes'])
