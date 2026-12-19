# HORTS · Prototip MCP T243

Prototip de consulta en català per provar com un client MCP pot llegir totals anuals de T243. És codi de referència en desenvolupament: no és un servei oficial ni conté dades municipals reals. No es connecta a BPM, CKAN ni a cap base de dades municipal.

| Què busques? | On és? |
| --- | --- |
| Codi del servidor i del client de comprovació | [`t243_mcp.py`](t243_mcp.py) |
| Mostra de dades fictícies | [`t243-exemple.csv.txt`](t243-exemple.csv.txt), versió `fictici-t243-v1` |
| URL del servei per configurar un client MCP | Encara no disponible. Serà una adreça HTTPS separada del repositori, amb el camí `/mcp`, quan es validi un allotjament autoritzat. |

## Què es pot preguntar?

El servidor ofereix una sola eina de lectura: `comptar_expedients_t243`. Retorna el resultat, la font i la data de tall quan la mostra en té.

- «Quants expedients T243 hi ha el 2025 en la mostra?» → 37 expedients ficticis; tall simulat `2026-01-15T12:00:00+01:00`.
- «I el 2026?» → zero explícit. Per al 2024 la mostra indica que no hi ha dada disponible i no retorna cap total.
- No es poden consultar carrers, expedients individuals ni dades personals. L'eina no escriu ni modifica cap dada.

## Provar-ho en local

Cal Python 3.10 o posterior. A Linux o macOS:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python t243_mcp.py --proves-http
.venv/bin/python t243_mcp.py --proves
```

Per provar manualment amb un client compatible amb Streamable HTTP, arrenca `t243_mcp.py --servidor-http` dins l'entorn virtual i connecta'l a `http://127.0.0.1:8765/mcp`. Aquesta adreça només funciona al mateix equip.

## Estat de la connexió externa

El paquet de proves s'ha verificat en local per Streamable HTTP i per HTTPS amb un proxy local. A la prova temporal de GitHub Codespaces, el reenviament va arribar al servidor però l'inici de la connexió MCP va rebre HTTP 421 amb el control estricte de `Host`; no es va servir cap consulta i el port va tornar a ser privat. Queda pendent validar una URL de proves autoritzada amb aquests controls i amb un client extern sense iniciar sessió.

Per a futures revisions, mantingueu el codi i el CSV de prova separats de les dades reals. Quan hi hagi una URL de proves validada, afegiu-hi la configuració exacta del client, la font de dades i la data de l'última comprovació externa.
