# torupto_v3

Bot Telegram qui télécharge des médias depuis un lien.

## Statistiques

Le bot compte les commandes utilisées. Par défaut, il les enregistre dans `database/bot_db.json`. Avec `DATABASE_URL`, il les enregistre dans MariaDB :

```
DATABASE_URL=mysql://utilisateur:motdepasse@hote:3306/base
```

Les caractères spéciaux du mot de passe s'écrivent en pourcent (`@` devient `%40`). Les tables sont créées au démarrage. Si MariaDB est injoignable à ce moment, le bot s'arrête. Si elle tombe plus tard, les commandes marchent toujours, mais ne sont plus comptées.

### Passer du JSON à MariaDB

1. Arrêter le bot. Ne jamais lancer deux instances avec le même jeton.
2. Copier les données, avec `bot_db.json` dans `./database` :

   ```
   docker run --rm -v ./database:/torupto/database:ro -e DATABASE_URL ghcr.io/slendymilky/torupto:<version> \
     python3 migrate_json_to_mariadb.py
   ```

3. Définir `DATABASE_URL` pour le bot et le démarrer.

Le script ne modifie pas le JSON et compare les nombres de lignes avant de valider. On peut le relancer sans rien compter deux fois. Si MariaDB contient des lignes différentes du JSON, il s'arrête sans rien écrire. `--remplacer` abandonne ces lignes : ne pas l'utiliser une fois le bot passé sur MariaDB, car les anciens chiffres reviendraient.

## Publier une version

Un push sur `main` publie `latest` et `sha-<commit>`. Pour publier une version, mettre son numéro dans `VERSION`, puis pousser le tag `v` correspondant (par exemple `v1.2.0`) ou créer une release GitHub avec ce tag. L'image `ghcr.io/slendymilky/torupto:1.2.0` est publiée sans toucher à `latest`. Son digest est dans le résumé de l'exécution.

## Tests

```
python -m unittest discover -s tests
```

Avec `TEST_DATABASE_URL`, les tests utilisent aussi une base MariaDB jetable, dont les tables sont supprimées.
