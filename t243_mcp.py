"""Pilot MCP T243 per stdio i Streamable HTTP. Només dades fictícies."""
import argparse
import asyncio
import csv
import hashlib
import io
import json
import re
import socket
import ssl
import sys
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings

EINA = "comptar_expedients_t243"
CAMPS = ["any", "disponibilitat", "total", "tall", "versio"]
DEMO = Path(__file__).resolve().with_name("t243-exemple.csv.txt")
EMPREMTA_MOSTRA = "5095615904f219cc7d1faedbb1df1996dbffe493975a133f4290cfb7eee97b66"
MAX_BYTES = 64 * 1024
HOST = "127.0.0.1"
PORT = 8765
MCP_PATH = "/mcp"
DEFINICIO = (
    "Expedients registrats al sistema municipal amb data d'alta en l'any consultat "
    "i classificats com a T243 a la còpia de referència, independentment del tipus "
    "original. Cada expedient es compta una vegada, inclosos els de prova, els "
    "anul·lats i els tancats. Una reobertura no és una alta nova. "
    "No mesura la demanda real ni el nombre de llicències concedides."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "any": {"type": "integer", "minimum": 1000, "maximum": 9999,
                "description": "Any de la data d'alta"},
        "carrer": {"type": "string", "minLength": 1, "maxLength": 160,
                   "description": "Indica'l si es demana un carrer. El CSV no té aquest desglossament; no retornis el total municipal com si fos del carrer."},
    },
    "required": ["any"],
    "additionalProperties": False,
}


def llegir_csv(ruta, *, mostra_exacta=False):
    """Llegeix i valida el CSV sencer abans de retornar cap registre."""
    if not ruta.is_file():
        raise OSError("Fitxer no disponible")
    with ruta.open("rb") as origen:
        dades = origen.read(MAX_BYTES + 1)
    if len(dades) > MAX_BYTES:
        raise ValueError("CSV massa gran")
    if mostra_exacta and hashlib.sha256(dades).hexdigest() != EMPREMTA_MOSTRA:
        raise ValueError("El pilot TIC només admet la mostra original")
    lector = csv.reader(io.StringIO(dades.decode("utf-8-sig"), newline=""), strict=True)
    if next(lector, None) != CAMPS:
        raise ValueError("Capçalera no vàlida")
    files = {}
    for fila in lector:
        if len(fila) != len(CAMPS):
            raise ValueError("Nombre de camps incorrecte")
        any_, estat, total, tall, versio = fila
        if not re.fullmatch(r"[1-9][0-9]{3}", any_) or int(any_) in files:
            raise ValueError("Any incorrecte o duplicat")
        # Barrera contra errors accidentals, no és una prova d'origen de les dades.
        if not re.fullmatch(r"fictici-[a-z0-9][a-z0-9._-]{0,55}", versio):
            raise ValueError("La maqueta només admet versions amb prefix fictici-")
        fila_validada = {"estat": estat, "versio": versio}
        if estat == "disponible":
            if not re.fullmatch(r"(?:0|[1-9][0-9]{0,14})", total):
                raise ValueError("El total ha de ser un enter no negatiu")
            if not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
                r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", tall
            ):
                raise ValueError("El tall ha de tenir data, hora i zona")
            datetime.fromisoformat(tall[:-1] + "+00:00" if tall.endswith("Z") else tall)
            fila_validada.update(total=int(total), data_tall=tall)
        elif estat != "no_disponible" or total or tall:
            raise ValueError("Estat desconegut o camps plens quan la dada no està disponible")
        files[int(any_)] = fila_validada
    return files


def crear_servidor(ruta, *, mostra_exacta=False):
    servidor = Server("demo-t243-csv", version="3.0.0")

    @servidor.list_tools()
    async def llistar_eines():
        return [types.Tool(
            name=EINA,
            description=("Recompte anual municipal de T243 a Sant Vicenç dels Horts amb dades fictícies. "
                         "No confonguis sense dada amb zero. No admet desglossament per carrer; si te'l "
                         "demanen, no substitueixis la resposta pel total municipal."),
            inputSchema=SCHEMA,
            annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                               idempotentHint=True, openWorldHint=False),
        )]

    @servidor.call_tool()
    async def comptar(nom, args):
        if nom != EINA:
            raise ValueError("Eina desconeguda")
        any_ = args["any"]
        # El validador JSON Schema accepta números com 2025.0 si són enters matemàtics.
        any_ = int(any_)
        resposta = {
            "any": any_, "municipi": "Sant Vicenç dels Horts",
            "unitat": "expedients diferents", "definicio": DEFINICIO,
            "font": "CSV local fictici, sense dades municipals",
            "fictici": True, "versio": None,
        }
        if "carrer" in args:
            if not args["carrer"].strip():
                raise ValueError("El carrer no pot ser buit")
            return {**resposta, "estat": "no_admes", "motiu": "sense_desglossament_per_carrer",
                    "missatge": "El CSV només conté totals municipals per any; no hi ha dades per carrer."}
        try:
            fila = llegir_csv(ruta, mostra_exacta=mostra_exacta).get(any_)
        except (OSError, ValueError, csv.Error):
            return {**resposta, "estat": "error_font", "motiu": "csv_illegible_o_invalid",
                    "missatge": "No es pot llegir o validar el CSV. No s'ha retornat cap total."}
        if fila is None:
            return {**resposta, "estat": "no_disponible", "motiu": "any_absent",
                    "missatge": "No hi ha cap fila per a l'any consultat."}
        if fila["estat"] == "no_disponible":
            return {**resposta, **fila, "motiu": "fila_no_disponible",
                    "missatge": "L'any figura al CSV, però el total no està disponible."}
        return {**resposta, **fila}

    return servidor


async def servir(ruta):
    servidor = crear_servidor(ruta)
    async with stdio_server() as (lectura, escriptura):
        await servidor.run(lectura, escriptura, servidor.create_initialization_options())


def url_local(port=PORT):
    return f"http://{HOST}:{port}{MCP_PATH}"


def domini_tic(valor):
    if len(valor) > 253 or "." not in valor or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
        for part in valor.split(".")
    ) or not re.search(r"[a-z]", valor.rsplit(".", 1)[-1]):
        raise argparse.ArgumentTypeError("Indica un domini DNS complet en minúscules, sense port")
    return valor


def url_https_tic(valor, *, origen=False):
    try:
        url = urlsplit(valor)
        domini = domini_tic(url.hostname or "")
        port = url.port
        autoritat = domini if port is None else f"{domini}:{port}"
        cami = "" if origen else MCP_PATH
        if (port is not None and port < 1) or valor != f"https://{autoritat}{cami}":
            raise ValueError
    except (ValueError, argparse.ArgumentTypeError) as exc:
        exemple = "https://client.example.test" if origen else "https://mcp.example.test/mcp"
        raise argparse.ArgumentTypeError(f"Indica una URL HTTPS exacta, com {exemple}") from exc
    return valor


def app_http(ruta, port, *, domini=None, origens=()):
    autoritat = f"{HOST}:{port}"
    hosts = [autoritat] if domini is None else [domini]
    origins = [f"http://{autoritat}"] if domini is None else list(origens)
    seguretat = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )
    filtre = TransportSecurityMiddleware(seguretat)
    gestor = StreamableHTTPSessionManager(
        app=crear_servidor(ruta, mostra_exacta=domini is not None),
        json_response=True,
        stateless=True,
        security_settings=seguretat,
    )

    @asynccontextmanager
    async def cicle_de_vida(_app):
        async with gestor.run():
            yield

    class EndpointMCP:
        async def __call__(self, scope, receive, send):
            if scope["method"] == "GET":
                # No oferim cap canal SSE. Valida Host i Origin abans del 405.
                resposta = await filtre.validate_request(Request(scope, receive))
                if resposta is None:
                    resposta = Response(status_code=405, headers={"Allow": "POST"})
                await resposta(scope, receive, send)
                return
            await gestor.handle_request(scope, receive, send)

    return Starlette(routes=[Route(MCP_PATH, endpoint=EndpointMCP())],
                     lifespan=cicle_de_vida)


async def provar_http(ruta):
    # Port dinàmic reservat al loopback: no interfereix amb el servidor manual.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as escolta:
        escolta.bind((HOST, 0))
        port = escolta.getsockname()[1]
        servidor = uvicorn.Server(uvicorn.Config(
            app_http(ruta, port), host=HOST, port=port, lifespan="on",
            proxy_headers=False, log_level="warning",
        ))
        tasca = asyncio.create_task(servidor.serve(sockets=[escolta]))
        try:
            async def esperar_servidor():
                while not servidor.started:
                    if tasca.done():
                        await tasca
                        raise RuntimeError("El servidor HTTP no ha arrencat")
                    await asyncio.sleep(0.02)

            await asyncio.wait_for(esperar_servidor(), timeout=5)
            await executar_client(ruta, autoprova=True, http_port=port)
        finally:
            servidor.should_exit = True
            await tasca


def imprimir(contingut):
    print(json.dumps(contingut, ensure_ascii=False), flush=True)


@asynccontextmanager
async def obrir_client(ruta, http_port):
    if http_port is not None:
        # No fa servir credencials, proxies d'entorn ni redireccions.
        async with httpx.AsyncClient(trust_env=False, timeout=10.0) as http:
            async with streamable_http_client(url_local(http_port), http_client=http) as fluxos:
                yield fluxos[:2]
        return
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).resolve()), "--servidor", "--csv", str(ruta)],
    )
    async with stdio_client(params) as fluxos:
        yield fluxos


async def executar_client(ruta, anys=(), carrer=None, autoprova=False, http_port=None):
    transport = "Streamable HTTP" if http_port is not None else "stdio"
    async with obrir_client(ruta, http_port) as (lectura, escriptura):
        async with ClientSession(lectura, escriptura) as sessio:
            inici = await sessio.initialize()
            llista = await sessio.list_tools()
            imprimir({"mcp": inici.protocolVersion, "servidor": inici.serverInfo.name,
                      "transport": transport, "eines": [e.name for e in llista.tools]})

            async def consulta(any_, **filtres):
                resultat = await sessio.call_tool(EINA, {"any": any_, **filtres})
                if resultat.isError or resultat.structuredContent is None:
                    raise RuntimeError("La crida MCP no ha retornat una resposta de dades")
                resposta = resultat.structuredContent
                imprimir(resposta)
                return resposta

            if not autoprova:
                filtres = {} if carrer is None else {"carrer": carrer}
                for any_ in anys or (2025, 2026, 2024, 2023):
                    await consulta(any_, **filtres)
                return

            assert len(llista.tools) == 1 and llista.tools[0].inputSchema == SCHEMA
            inicial = await consulta(2025)
            assert inicial["estat"] == "disponible" and inicial["total"] == 37
            assert inicial["data_tall"] == "2026-01-15T12:00:00+01:00"
            assert inicial["versio"] == "fictici-t243-v1" and inicial["fictici"] is True
            zero = await consulta(2026)
            assert zero["estat"] == "disponible" and zero["total"] == 0
            no_disponible = await consulta(2024)
            assert no_disponible["motiu"] == "fila_no_disponible"
            absent = await consulta(2023)
            assert absent["motiu"] == "any_absent"
            assert all(r["estat"] == "no_disponible" and "total" not in r
                       for r in (no_disponible, absent))
            carrer = await consulta(2025, carrer="carrer de Barcelona")
            assert carrer["estat"] == "no_admes" and "total" not in carrer
            assert carrer["motiu"] == "sense_desglossament_per_carrer"

            for arguments in ({}, {"any": "2025"}, {"any": True}, {"any": 999},
                              {"any": 2025, "carrer": " "}, {"any": 2025, "barri": "X"}):
                resultat = await sessio.call_tool(EINA, arguments)
                assert resultat.isError, arguments

            original = ruta.read_text(encoding="utf-8")
            modificat = original.replace(",37,", ",61,", 1).replace("fictici-t243-v1", "fictici-t243-v2")
            ruta.write_text(modificat, encoding="utf-8")
            nou = await consulta(2025)
            assert nou["total"] == 61 and nou["versio"] == "fictici-t243-v2"

            for inv in (
                original.replace("any,", "exercici,", 1),
                original + original.splitlines()[1] + "\n",
                original.replace(",37,", ",,", 1),
                original.replace(",37,", ",-1,", 1),
                original.replace("2024,no_disponible,,", "2024,no_disponible,0,", 1),
                original.replace("2026-01-15", "2026-02-31", 1),
                original.replace("+01:00", "+01:75", 1),
                original.replace("fictici-t243-v1", "pilot-v1"),
                'any,disponibilitat,total,tall,versio\n"',
            ):
                ruta.write_text(inv, encoding="utf-8")
                error = await consulta(2025)
                assert error["estat"] == "error_font" and "total" not in error
            ruta.unlink()
            error = await consulta(2025)
            assert error["estat"] == "error_font" and "total" not in error
            print(f"PASS: MCP {transport}, lectura CSV, 37 → 61 sense reiniciar, zero, "
                  "sense dada, carrer no admès, arguments invàlids i errors de font.")


async def verificar_https(url, ca):
    esperat = {
        (2025, None): ("disponible", None, 37),
        (2026, None): ("disponible", None, 0),
        (2024, None): ("no_disponible", "fila_no_disponible", None),
        (2023, None): ("no_disponible", "any_absent", None),
        (2025, "carrer de Barcelona"): ("no_admes", "sense_desglossament_per_carrer", None),
    }
    # Un client nou, sense credencials, galetes prèvies, redireccions ni servidor intermediari d'entorn.
    tls = ssl.create_default_context(cafile=str(ca)) if ca else True
    async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=10.0) as http:
        async with streamable_http_client(url, http_client=http) as fluxos:
            async with ClientSession(*fluxos[:2]) as sessio:
                inici = await sessio.initialize()
                llista = await sessio.list_tools()
                if [(e.name, e.inputSchema) for e in llista.tools] != [(EINA, SCHEMA)]:
                    raise RuntimeError("El catàleg MCP no coincideix amb el pilot T243")
                imprimir({"mcp": inici.protocolVersion, "servidor": inici.serverInfo.name,
                          "eines": [e.name for e in llista.tools]})
                for (any_, carrer), (estat, motiu, total) in esperat.items():
                    args = {"any": any_} if carrer is None else {"any": any_, "carrer": carrer}
                    resultat = await sessio.call_tool(EINA, args)
                    dades = resultat.structuredContent or {}
                    total_ok = ("total" not in dades) if total is None else (
                        type(dades.get("total")) is int and dades["total"] == total
                    )
                    if (resultat.isError or dades.get("any") != any_ or dades.get("fictici") is not True
                        or (dades.get("estat"), dades.get("motiu")) != (estat, motiu) or not total_ok):
                        raise RuntimeError(f"La resposta MCP no coincideix amb la mostra: {args}")
                    imprimir({"consulta": args, "resposta": dades})
    # GET amb Accept correcte ha de donar 405 en el mode sense estat, no HTML.
    # Només es comprova l'URL autoritzada indicada, amb el mateix certificat verificat.
    async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=10.0) as http:
        accept = {"Accept": "text/event-stream"}
        normal = await http.get(url, headers=accept)
        denegada = await http.get(url, headers={**accept, "Origin": "https://origen-no-autoritzat.invalid"})
        if (normal.status_code, denegada.status_code) != (405, 403):
            raise RuntimeError(f"GET esperat 405 / Origin no admès 403; rebut {normal.status_code} / {denegada.status_code}")
    print("PASS: TLS verificat, MCP sense login, cinc respostes fictícies, GET 405 i Origin no admès 403.")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("anys", nargs="*", type=int, help="anys que es volen consultar")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--servidor", action="store_true", help="només servidor MCP per stdio")
    mode.add_argument("--proves", action="store_true", help="proves stdio amb còpia temporal")
    mode.add_argument("--servidor-http", action="store_true", help=f"servidor MCP local a {url_local()}")
    mode.add_argument("--client-http", action="store_true", help=f"consulta el servidor MCP a {url_local()}")
    mode.add_argument("--proves-http", action="store_true", help="proves HTTP amb còpia temporal")
    mode.add_argument("--servidor-tic", type=domini_tic, metavar="DOMINI",
                      help="pilot darrere del proxy HTTPS del mateix host, escolta només a loopback")
    mode.add_argument("--verificar-https", type=url_https_tic, metavar="URL",
                      help="verifica el pilot fictici a l'URL HTTPS autoritzada")
    parser.add_argument("--origen-tic", action="append", default=[], metavar="ORIGEN",
                        type=lambda v: url_https_tic(v, origen=True),
                        help="origen HTTPS exacte aprovat per TIC (repetible; per defecte cap)")
    parser.add_argument("--ca-tic", type=Path, help="CA aprovada específicament per a la verificació HTTPS")
    parser.add_argument("--csv", type=Path, help="ruta local a un CSV fictici")
    parser.add_argument("--carrer", help="prova del límit de desglossament")
    opt = parser.parse_args()
    if opt.origen_tic and not opt.servidor_tic:
        parser.error("--origen-tic només s'admet amb --servidor-tic")
    if opt.ca_tic and not opt.verificar_https:
        parser.error("--ca-tic només s'admet amb --verificar-https")
    if opt.servidor_tic or opt.verificar_https:
        if opt.anys or opt.carrer is not None or opt.csv is not None:
            parser.error("El pilot TIC només fa servir la mostra adjunta i no admet filtres locals")
        if opt.servidor_tic:
            llegir_csv(DEMO, mostra_exacta=True)
            uvicorn.run(app_http(DEMO, PORT, domini=opt.servidor_tic, origens=opt.origen_tic),
                        host=HOST, port=PORT, lifespan="on", proxy_headers=False,
                        server_header=False, access_log=False)
        else:
            asyncio.run(verificar_https(opt.verificar_https, opt.ca_tic))
    elif opt.servidor or opt.servidor_http:
        if opt.anys or opt.carrer is not None:
            parser.error("En mode servidor, el client envia els arguments")
        if opt.servidor_http and opt.csv is not None:
            parser.error("El servidor HTTP només llegeix la mostra adjunta")
        if opt.servidor_http:
            uvicorn.run(app_http(DEMO, PORT), host=HOST, port=PORT,
                        lifespan="on", proxy_headers=False)
        else:
            asyncio.run(servir((opt.csv or DEMO).resolve()))
    elif opt.proves or opt.proves_http:
        if opt.anys or opt.csv is not None or opt.carrer is not None:
            parser.error("Les proves fan servir només la mostra adjunta")
        with tempfile.TemporaryDirectory(prefix="t243-prova-") as carpeta:
            copia = Path(carpeta) / "mostra.csv"
            copia.write_bytes(DEMO.read_bytes())
            if opt.proves_http:
                asyncio.run(provar_http(copia))
            else:
                asyncio.run(executar_client(copia, autoprova=True))
    elif opt.client_http:
        if opt.csv is not None:
            parser.error("El client HTTP no llegeix cap CSV directament")
        asyncio.run(executar_client(DEMO, opt.anys, opt.carrer, http_port=PORT))
    else:
        asyncio.run(executar_client((opt.csv or DEMO).resolve(), opt.anys, opt.carrer))


if __name__ == "__main__":
    main()
