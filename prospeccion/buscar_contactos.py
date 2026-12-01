"""
Busca la web propia y un mail de contacto de cada empresa, sin navegador ni APIs pagas.

1. Busca la razon social en DuckDuckGo (version HTML).
2. Elige el primer resultado cuyo dominio coincide con el nombre de la empresa
   (descarta directorios, redes sociales y portales).
3. Entra a la web y a sus paginas de contacto / nosotros y junta los mails
   del mismo dominio.
4. Si la web no publica mail, busca "<dominio> email" y acepta solo mails de ese dominio.

Uso:
    python prospeccion/buscar_contactos.py --cuits 30639277115,30707416528
    python prospeccion/buscar_contactos.py --limite 100     (las que faltan, por monto)
Salida: datos/contactos_web.csv (se actualiza, no se pisa lo anterior)
"""
import argparse
import csv
import html
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATOS = os.path.join(RAIZ, "datos")
SALIDA = os.path.join(DATOS, "contactos_web.csv")
CAMPOS = ["cuit", "razon_social", "web", "email", "como", "telefono", "whatsapp", "estado", "fecha", "version"]
VERSION = "2"  # 2 = tambien busca telefono y WhatsApp

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
RE_MAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
MAIL_BASURA = re.compile(r"sentry|wixpress|ejemplo|example|misitio|tudominio|domain\.com|jane\.doe|john\.doe|"
                         r"noreply|no-reply|denuncia|rrhh|cv@|empleo|trabaja|\.png$|\.jpg$|\.webp$|\.gif$|\.svg$", re.I)
NO_EMPRESA = re.compile(
    r"linkedin|facebook|instagram|twitter|x\.com|youtube|tiktok|wikipedia|mercadolibre|google|"
    r"indicadores\.ar|dateas|cuitonline|datok|dnb\.com|zoominfo|emis\.com|paginasamarillas|"
    r"todosnegocios|firmania|guiaempresas|argentino\.com|granguia|portal-industrial|veritradecorp|"
    r"buenosairescompras|gob\.ar|boletinoficial|scribd|panjiva|prospeo|contactout|deepenrich|"
    r"duckduckgo|bing\.com|w20argentina|infobae|clarin|lanacion|cronista|edu\.ar|org\.ar", re.I)
SIGLAS = {"sa", "srl", "sas", "saic", "sacif", "saicfi", "sacifi", "ute", "ut", "sh", "s", "a", "r", "l",
          "de", "del", "la", "las", "los", "el", "y", "e", "en", "argentina", "arg", "sociedad",
          "anonima", "responsabilidad", "limitada", "cia", "compania", "grupo",
          "laboratorio", "laboratorios", "drogueria", "industrial", "servicios", "medica", "medical",
          "comercial", "distribuidora", "ingenieria", "tecnica", "tecnicas", "hospitalaria"}
CONTACTO = re.compile(r"contact|nosotros|empresa|about|quienes", re.I)


def norm(s):
    s = unicodedata.normalize("NFD", str(s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def tokens(razon):
    return [t for t in re.split(r"[^a-z0-9]+", norm(razon)) if len(t) >= 4 and t not in SIGLAS]


import ssl
SIN_VERIFICAR = ssl.create_default_context()
SIN_VERIFICAR.check_hostname = False
SIN_VERIFICAR.verify_mode = ssl.CERT_NONE


def pedir(url, data=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Accept-Language": "es-AR,es;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(1_500_000).decode("utf-8", "ignore"), r.geturl()
    except urllib.error.URLError as ex:
        # muchas webs argentinas tienen la cadena del certificado incompleta: solo leemos paginas publicas
        if "CERTIFICATE_VERIFY_FAILED" not in str(ex):
            raise
        with urllib.request.urlopen(req, timeout=timeout, context=SIN_VERIFICAR) as r:
            return r.read(1_500_000).decode("utf-8", "ignore"), r.geturl()


def buscar(q):
    """Devuelve [(url, texto)] de DuckDuckGo HTML."""
    cuerpo, _ = pedir("https://html.duckduckgo.com/html/", urllib.parse.urlencode({"q": q, "kl": "ar-es"}).encode())
    res = []
    for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=class="result__a"|$)', cuerpo, re.S):
        href = html.unescape(m.group(1))
        u = re.search(r"uddg=([^&]+)", href)
        if u:
            href = urllib.parse.unquote(u.group(1))
        texto = re.sub(r"<[^>]+>", " ", html.unescape(m.group(2) + " " + m.group(3)))
        res.append((href, re.sub(r"\s+", " ", texto)))
    if not res and ("anomaly" in cuerpo.lower() or "captcha" in cuerpo.lower()):
        raise RuntimeError("DuckDuckGo pidio verificacion (bloqueo)")
    return res


def buscar_bing(q):
    cuerpo, _ = pedir("https://www.bing.com/search?" + urllib.parse.urlencode({"q": q, "setlang": "es", "cc": "AR"}))
    res = []
    for m in re.finditer(r'<li class="b_algo"(.*?)</li>', cuerpo, re.S):
        bloque = m.group(1)
        a = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"', bloque)
        if not a:
            continue
        texto = re.sub(r"<[^>]+>", " ", html.unescape(bloque))
        res.append((html.unescape(a.group(1)), re.sub(r"\s+", " ", texto)))
    return res


MOTOR = {"nombre": "duckduckgo"}


def buscar_web(q):
    """Usa DuckDuckGo y, si bloquea, Bing."""
    if MOTOR["nombre"] == "duckduckgo":
        try:
            return buscar(q)
        except RuntimeError:
            print("   DuckDuckGo bloqueo: paso a Bing")
            MOTOR["nombre"] = "bing"
    return buscar_bing(q)


LEGALES = {"sa", "srl", "sas", "saic", "sacif", "saicfi", "sacifi", "ute", "ut", "sh", "s", "a", "r", "l",
           "sociedad", "anonima", "responsabilidad", "limitada", "y", "de", "del", "la", "el", "los", "las"}


def adivinar(toks, razon=""):
    """Prueba dominios armados con el nombre (nombre.com.ar, nombre.com) y confirma que la pagina hable de la empresa."""
    candidatos = []
    juntos = "".join(toks[:2])
    completos = [t for t in re.split(r"[^a-z0-9]+", norm(razon)) if t and t not in LEGALES]
    bases = [juntos, "".join(completos[:2]), "".join(completos[:3])]
    if len(toks) == 1:  # un nombre generico solo ("rayos") lleva a otra empresa
        bases.append(toks[0])
    for base in dict.fromkeys(b for b in bases if len(b) >= 4):
        for tld in (".com.ar", ".com"):
            candidatos.append(base + tld)
    for d in candidatos:
        try:
            cuerpo, final = pedir("https://" + d, timeout=20)
        except Exception as ex1:
            try:
                cuerpo, final = pedir("http://" + d, timeout=20)
            except Exception as ex2:
                if "Name or service" not in str(ex2) and "nodename" not in str(ex2):
                    print(f"   {d}: {ex2}")
                continue
        titulo = norm(" ".join(re.findall(r"<title[^>]*>(.*?)</title>", cuerpo, re.S | re.I)))
        texto = norm(re.sub(r"<[^>]+>", " ", cuerpo[:200000]))
        ok = any(t in titulo for t in toks) or sum(texto.count(t) for t in toks) >= 2
        df = dominio(final)
        if not coincide(df, toks):
            ok = False  # redirigio a otro dominio
        if ok and not df.endswith(".ar") and not re.search(r"argentina|buenos aires|caba|\+54|\(011\)|\b011\b", texto):
            ok = False  # un .com sin rastro de Argentina suele ser otra empresa con el mismo nombre
        if not ok:
            print(f"   {d} existe pero no menciona a la empresa")
        if ok:
            if not NO_EMPRESA.search(dominio(final)):
                return f"{urllib.parse.urlparse(final).scheme}://{urllib.parse.urlparse(final).netloc}/"
    return ""


def dominio(url):
    d = urllib.parse.urlparse(url).netloc.lower()
    return d[4:] if d.startswith("www.") else d


def base_dominio(d):
    return d.split(".")[0]


def coincide(d, toks):
    b = norm(base_dominio(d)).replace("-", "")
    return any(t in b or (len(b) >= 5 and b in t) for t in toks)


def cf_decode(hexa):
    try:
        k = int(hexa[:2], 16)
        return "".join(chr(int(hexa[i:i + 2], 16) ^ k) for i in range(2, len(hexa), 2))
    except ValueError:
        return ""


def desofuscar(texto):
    """Mails escondidos por Cloudflare, entidades HTML y formas tipo 'info [at] dominio'."""
    texto = html.unescape(texto)
    extra = [cf_decode(h) for h in re.findall(r'data-cfemail="([0-9a-fA-F]+)"', texto)]
    extra += [cf_decode(h) for h in re.findall(r"email-protection#([0-9a-fA-F]+)", texto)]
    texto = re.sub(r"\s*(\[|\()\s*(at|arroba)\s*(\]|\))\s*", "@", texto, flags=re.I)
    return texto + " " + " ".join(extra)


def mails_de(texto, d):
    texto = desofuscar(texto)
    b = base_dominio(d)
    out = []
    for m in RE_MAIL.findall(texto):
        m = m.lower().strip(".")
        if MAIL_BASURA.search(m):
            continue
        if base_dominio(m.split("@")[1]) == b and m not in out:
            out.append(m)
    return out


RE_TEL_HREF = re.compile(r'href="tel:([^"]+)"', re.I)
RE_WA = re.compile(r"(?:wa\.me/|api\.whatsapp\.com/send\?phone=|whatsapp\.com/send\?phone=)\+?(\d{10,15})", re.I)
RE_TEL_TXT = re.compile(r"(?<![\d/.-])(?:\+?54[\s.-]?)?(?:9[\s.-]?)?(?:\(?0?(?:11|[2368]\d{1,3})\)?[\s.-]?)?(?:15[\s.-]?)?\d{3,4}[\s.-]\d{4}(?![\d/.-])"
                        r"|0800[\s.-]?\d{3}[\s.-]?\d{4}|0810[\s.-]?\d{3}[\s.-]?\d{4}")


def tel_valido(t):
    if re.fullmatch(r"\s*(19|20)\d\d\s*[-–/]\s*(19|20)\d\d\s*", t):
        return False  # rango de anios, no telefono
    dig = re.sub(r"\D", "", t)
    if dig.startswith("0800") or dig.startswith("0810"):
        return len(dig) == 11
    if dig.startswith("54"):
        dig = dig[2:]
    if dig.startswith("9"):
        dig = dig[1:]
    if dig.startswith("0"):
        dig = dig[1:]
    # numero argentino completo: 10 digitos (caracteristica + abonado); 8 = fijo de AMBA sin 11
    if len(dig) == 8 and not dig.startswith(("15", "0")):
        return True
    return len(dig) == 10 and not re.fullmatch(r"(\d)\1+", dig)


def telefonos_de(cuerpo):
    cuerpo = html.unescape(cuerpo)
    tels, was = [], []
    for t in RE_TEL_HREF.findall(cuerpo):
        t = urllib.parse.unquote(t).strip()
        if tel_valido(t) and t not in tels:
            tels.append(t)
    for w in RE_WA.findall(cuerpo):
        if w not in was:
            was.append(w)
    texto = re.sub(r"<script.*?</script>|<style.*?</style>", " ", cuerpo, flags=re.S | re.I)
    texto = re.sub(r"<[^>]+>", " ", texto)
    for m in RE_TEL_TXT.finditer(texto):
        t = re.sub(r"\s+", " ", m.group(0)).strip()
        contexto = texto[max(0, m.start() - 40):m.start()].lower()
        if re.search(r"cuit|cuil|dni|cbu|iva|ib\b|ingresos brutos|habilitaci|resoluci|disposici|n[°º]", contexto):
            continue
        if tel_valido(t) and t not in tels:
            tels.append(t)
    return tels, was


def preferido(mails):
    for pref in ("info@", "contacto@", "ventas@", "comercial@", "administracion@", "consultas@", "clientes@"):
        for m in mails:
            if m.startswith(pref):
                return m
    return mails[0] if mails else ""


RE_SOCIEDAD = re.compile(r"\b(s\.?\s?a\.?|s\.?r\.?l\.?|s\.?a\.?s\.?|s\.?a\.?i\.?c|sacif\w*|saic\w*|u\.?t\.?e?|sociedad|cooperativa|asociaci|fundaci|sucesi)\b", re.I)


def procesar(emp):
    razon = emp["razon_social"]
    toks = tokens(razon)
    if toks and not RE_SOCIEDAD.search(razon):
        # persona humana: el dominio tiene que llevar el apellido (el nombre de pila solo trae homonimos)
        toks = [toks[-1]]
    if not toks:
        return {"estado": "sin nombre buscable"}
    web = adivinar(toks, razon)
    resultados = [] if web else buscar_web(razon + " Argentina")
    for url, texto in resultados:
        d = dominio(url)
        if not d or NO_EMPRESA.search(d):
            continue
        if coincide(d, toks):
            web = f"{urllib.parse.urlparse(url).scheme}://{urllib.parse.urlparse(url).netloc}/"
            break
    if not web:
        return {"estado": "sin web propia"}
    d = dominio(web)
    encontrados = []
    tels, was = [], []

    def sumar_tels(cuerpo):
        t, w = telefonos_de(cuerpo)
        tels.extend(x for x in t if x not in tels)
        was.extend(x for x in w if x not in was)

    try:
        cuerpo, final = pedir(web)
        d = dominio(final) or d
        texto_home = norm(re.sub(r"<[^>]+>", " ", cuerpo[:200000]))
        if not coincide(d, toks) or (not d.endswith(".ar") and not re.search(r"argentina|buenos aires|caba|\+54|\(011\)", texto_home)):
            return {"web": "", "estado": "web dudosa (otra empresa)"}
        encontrados += mails_de(cuerpo, d)
        sumar_tels(cuerpo)
        links = []
        for h in re.findall(r'href="([^"#]+)"', cuerpo):
            u = urllib.parse.urljoin(final, html.unescape(h))
            if dominio(u) == d and CONTACTO.search(u) and u not in links:
                links.append(u)
        for camino in ("contacto", "contacto/", "contact", "contactenos", "nosotros"):
            u = urllib.parse.urljoin(final, "/" + camino)
            if u not in links:
                links.append(u)
        for u in links[:8]:
            try:
                pagina = pedir(u)[0]
                encontrados += [m for m in mails_de(pagina, d) if m not in encontrados]
                sumar_tels(pagina)
            except Exception:
                pass
    except Exception as ex:
        print(f"   no se pudo abrir {web}: {ex}")
    extra = {"telefono": " / ".join(tels[:2]), "whatsapp": " / ".join(was[:2])}
    if encontrados:
        return {"web": web, "email": preferido(encontrados), "como": "publicado en su web", "estado": "ok", **extra}
    time.sleep(2)
    for url, texto in buscar_web(f"{d} email contacto"):
        ms = mails_de(texto, d)
        if ms:
            return {"web": web, "email": preferido(ms), "como": "dominio propio; hallado en buscador", "estado": "ok", **extra}
    return {"web": web, "estado": "web sin mail publicado", **extra}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cuits", default="")
    ap.add_argument("--limite", type=int, default=50)
    args = ap.parse_args()

    empresas = list(csv.DictReader(open(os.path.join(DATOS, "caba_empresas.csv"), encoding="utf-8")))
    previos = {}
    if os.path.exists(SALIDA):
        previos = {r["cuit"]: r for r in csv.DictReader(open(SALIDA, encoding="utf-8"))}

    if args.cuits:
        pedidos = set(re.sub(r"\D", "", c) for c in args.cuits.split(","))
        lote = [e for e in empresas if e["cuit"] in pedidos]
    else:
        def monto(e):
            try:
                return -float(e.get("monto_total") or 0)
            except ValueError:
                return 0
        # pendientes: nunca buscadas o buscadas con la version vieja (sin telefono)
        lote = sorted([e for e in empresas if previos.get(e["cuit"], {}).get("version") != VERSION],
                      key=lambda e: (e["cuit"] in previos, monto(e)))[: args.limite]

    hoy = date.today().isoformat()
    bloqueos = 0
    for i, e in enumerate(lote, 1):
        try:
            r = procesar(e)
        except Exception as ex:
            r = {"estado": f"error: {ex}"[:120]}
            bloqueos += 1
        fila = {"cuit": e["cuit"], "razon_social": e["razon_social"], "web": r.get("web", ""),
                "email": r.get("email", ""), "como": r.get("como", ""), "telefono": r.get("telefono", ""),
                "whatsapp": r.get("whatsapp", ""), "estado": r["estado"], "fecha": hoy, "version": VERSION}
        previos[e["cuit"]] = fila
        print(f"{i:>3}. {e['razon_social'][:40]:<40} {fila['estado']:<24} {fila['web']:<35} {fila['email']:<30} {fila['telefono']} {fila['whatsapp']}")
        if bloqueos >= 5:
            print("Demasiados errores seguidos; corto la corrida.", file=sys.stderr)
            break
        time.sleep(4)

    with open(SALIDA, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS, extrasaction="ignore")
        w.writeheader()
        w.writerows(previos.values())
    ok = sum(1 for e in lote if previos.get(e["cuit"], {}).get("estado") == "ok")
    con_tel = sum(1 for e in lote if previos.get(e["cuit"], {}).get("telefono"))
    con_wa = sum(1 for e in lote if previos.get(e["cuit"], {}).get("whatsapp"))
    print(f"\nResumen: {len(lote)} buscadas, {ok} con mail, {con_tel} con telefono, {con_wa} con WhatsApp, bloqueos {bloqueos}")


if __name__ == "__main__":
    main()
