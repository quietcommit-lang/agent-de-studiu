"""Agent de studiu - versiunea 2: model AI local (Ollama) + calculator + căutare în PDF-uri + grinzi.

PDF-urile se pun în folderul "cursuri", lângă acest fișier.
Trebuie instalat o dată:  py -m pip install pypdf

Pornire:        python agent.py
Grinzi:         scrie 'grinda' la 'Tu:' (merge și fără Ollama)
Alt model:      python agent.py nume-model

Ideea unui agent, pe scurt (vezi funcția ruleaza_agentul):
  1. trimitem modelului întrebarea și descrierea uneltelor;
  2. modelul fie răspunde, fie cere o unealtă;
  3. dacă cere o unealtă, o rulăm noi și îi trimitem rezultatul;
  4. repetăm până când modelul răspunde.
"""

import ast
import json
import math
import operator
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

ADRESA = "http://localhost:11434/api/chat"
MODEL = "qwen3:8b"
FOLDER_CURSURI = Path(__file__).with_name("cursuri")
PASI_MAXIMI = 8  # ca agentul să nu se învârtă la nesfârșit

INSTRUCTIUNI = """Ești un asistent de studiu pentru un student la construcții.
Răspunzi în română, scurt și clar. Dacă îți lipsesc date, cere-le. Nu inventa valori.

Ai șase unelte:
1. calculator - calculează o expresie matematică.
   Funcții permise: sqrt, sin, cos, tan (în radiani), log, log10, exp, radians.
   Zecimalele se scriu cu punct.
   {"unealta": "calculator", "argumente": {"expresie": "(2 + 3) * 4"}}
2. cauta_in_cursuri - caută în PDF-urile studentului (cursuri, normative).
   Dă-i 2-6 cuvinte importante, în română.
   {"unealta": "cauta_in_cursuri", "argumente": {"cuvinte": "grosime perete conducta oțel"}}
3. arata_pasajul - îi arată studentului pasajul original din PDF, după numărul lui.
   {"unealta": "arata_pasajul", "argumente": {"numar": 1}}
4. mpa_in_bar - transformă presiunea din MPa în bar.
   {"unealta": "mpa_in_bar", "argumente": {"valoare": 0.3}}
5. bar_in_mpa - transformă presiunea din bar în MPa.
   {"unealta": "bar_in_mpa", "argumente": {"valoare": 3}}
6. grinda - rezolvă o grindă de oțel (reacțiuni, Mmax, profil I, tensiune, săgeată).
   tip 1: două reazeme cu sarcina q (dă L și q). tip 2: consolă (dă L, a și forța P).
   L și a în m, q în kN/m, P în kN, sigma_a în MPa.
   {"unealta": "grinda", "argumente": {"tip": 1, "L": 4, "q": 10, "sigma_a": 120}}
   {"unealta": "grinda", "argumente": {"tip": 2, "L": 3, "a": 1, "P": 10, "sigma_a": 120}}

Pentru orice calcul folosește calculatorul, nu calcula în minte.
Pentru întrebări despre cursuri, normative, reguli, proprietăți sau valori tehnice,
caută întâi în cursuri, chiar dacă știi deja răspunsul.
Ca să folosești o unealtă, răspunde DOAR cu un rând JSON ca în exemple, fără alt text.
Vei primi rezultatul în mesajul următor. Dacă nu ajunge, mai caută o dată cu alte cuvinte.
După o căutare, alege pasajul care răspunde la întrebare și folosește arata_pasajul.
Nu rescrie tu valorile din pasaj. Dacă niciun pasaj nu răspunde, spune că nu ai găsit informația."""


CERE_CAUTAREA = """Nu ai căutat în cursuri. Dacă întrebarea e despre o valoare, o proprietate, o regulă
sau o noțiune tehnică, caută acum. Răspunde DOAR cu un rând JSON, cu cuvintele potrivite întrebării:
{"unealta": "cauta_in_cursuri", "argumente": {"cuvinte": "..."}}
Dacă e doar un salut sau o discuție, repetă răspunsul de mai înainte."""


# ---------- Unealta: calculatorul ----------

OPERATII = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}
FUNCTII = {"sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
           "log": math.log, "log10": math.log10, "exp": math.exp, "radians": math.radians}
CONSTANTE = {"pi": math.pi, "e": math.e}


def calculator(expresie):
    """Calculează o expresie. Nu folosim eval(), care ar putea rula orice cod."""
    return calculeaza_nod(ast.parse(expresie.replace("^", "**"), mode="eval").body)


def calculeaza_nod(nod):
    if isinstance(nod, ast.Constant) and type(nod.value) in (int, float):
        return nod.value
    if isinstance(nod, ast.Name) and nod.id in CONSTANTE:
        return CONSTANTE[nod.id]
    if isinstance(nod, ast.UnaryOp) and type(nod.op) in OPERATII:
        return OPERATII[type(nod.op)](calculeaza_nod(nod.operand))
    if isinstance(nod, ast.BinOp) and type(nod.op) in OPERATII:
        stanga, dreapta = calculeaza_nod(nod.left), calculeaza_nod(nod.right)
        if isinstance(nod.op, ast.Pow):
            stanga = float(stanga)  # numerele uriașe dau eroare, nu blochează programul
        return OPERATII[type(nod.op)](stanga, dreapta)
    if (isinstance(nod, ast.Call) and isinstance(nod.func, ast.Name)
            and nod.func.id in FUNCTII and not nod.keywords):
        return FUNCTII[nod.func.id](*[calculeaza_nod(a) for a in nod.args])
    raise ValueError("expresie nepermisă")


# ---------- Unealta: căutarea în PDF-uri ----------

LUNGIME_FRAGMENT = 900  # caractere, cel mult
FRAGMENTE_AFISATE = 4
CUVINTE_IGNORATE = set("de la in din cu pe pentru si sau ce care este sunt cat cum unde un o a al ale "
                       "se nu mai fi va vor prin sa ca cel cea mica mare trebuie".split())
FRAGMENTE = []  # se umple la pornire, din folderul "cursuri"


def incarca_cursurile(folder):
    """Citește PDF-urile și le taie în fragmente care țin minte fișierul și pagina."""
    fragmente = []
    fisiere = sorted(folder.glob("*.pdf")) if folder.exists() else []
    if not fisiere:
        print(f"Nu am găsit PDF-uri în {folder}")
        return fragmente
    try:
        from pypdf import PdfReader
    except ImportError:
        print("Ca să citesc PDF-uri, instalează: py -m pip install pypdf")
        return fragmente
    for fisier in fisiere:
        print(f"Citesc {fisier.name}...", end=" ", flush=True)
        try:
            pagini = [pagina.extract_text() or "" for pagina in PdfReader(fisier).pages]
        except Exception as eroare:
            print(f"nu pot citi fișierul: {eroare}")
            continue
        inainte = len(fragmente)
        for numar, text in enumerate(pagini, start=1):
            for bucata in taie_in_fragmente(text):
                fragmente.append({"fisier": fisier.name, "pagina": numar, "text": bucata,
                                  "cuvinte": Counter(radacini(bucata))})
        fara_text = len(fragmente) == inainte
        print("nu are text (probabil e scanat)" if fara_text else f"{len(pagini)} pagini")
    return fragmente


def taie_in_fragmente(text):
    """Taie pagina la punctele numerotate (5.2.1, 5.2.2...).

    Punctele lungi se taie în bucăți, iar fiecare bucată își păstrează contextul:
    începutul punctului și titlul tabelului din care face parte.
    """
    text = repara_literele(" ".join(text.split()))
    text = re.sub(r"(\d) ,(\d)", r"\1,\2", text)  # '0 ,9' -> '0,9'
    fragmente = []
    for punct in re.split(r"(?<!\S)(?=\d+\.\d+(?:\.\d+)*\.? +[A-ZĂÂÎȘȚŞŢ])", text):
        start = 0
        while start < len(punct):
            bucata = punct[start:start + LUNGIME_FRAGMENT].strip()
            if start > 0:
                bucata = f"(din: {gaseste_contextul(punct, start)}) ... {bucata}"
            if len(bucata) > 40:
                fragmente.append(bucata)
            if start + LUNGIME_FRAGMENT >= len(punct):
                break
            # bucata următoare se suprapune puțin și începe la un cuvânt întreg
            start = punct.find(" ", start + LUNGIME_FRAGMENT - 200) + 1 or len(punct)
    return fragmente


def gaseste_contextul(punct, start):
    """Începutul punctului + titlul ultimului tabel de dinaintea bucății."""
    context = punct[:160].strip()
    tabele = list(re.finditer(r"Tabelul(?:ui)? (?:\d+|[A-Z])\b", punct[:start]))
    if tabele and tabele[-1].start() > 100:
        titlu = tabele[-1].start()
        context += " ... " + punct[titlu:titlu + 90].strip()
    return context


def repara_literele(text):
    """Unele cuvinte din PDF amestecă litere chirilice cu latine (Таbelul). Le face pe toate latine."""
    chirilice = str.maketrans("АВЕКМНОРСТХаеорсух", "ABEKMHOPCTXaeopcyx")

    def repara(potrivire):
        cuvant = potrivire.group()
        return cuvant.translate(chirilice) if re.search(r"[a-zA-Z]", cuvant) else cuvant

    return re.sub(r"\w+", repara, text)


def simplifica(text):
    """Litere mici, fără diacritice; scrierea veche și cea nouă devin la fel (adîncime = adâncime)."""
    text = re.sub(r"\bî", "i", text.lower()).replace("î", "a")
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


def radacini(text):
    """'Adîncimea conductelor' -> ['adanci', 'conduc']: potrivim și formele diferite ale cuvintelor."""
    cuvinte = re.findall(r"\w+", simplifica(text))
    return [c[:6] for c in cuvinte if c not in CUVINTE_IGNORATE and (len(c) > 1 or c.isdigit())]


def cauta_in_cursuri(cuvinte):
    """Găsește fragmentele cele mai potrivite. Cuvintele rare contează mai mult (metoda BM25)."""
    if not FRAGMENTE:
        return "Nu există cursuri încărcate."
    cautate = set(radacini(cuvinte))
    total = len(FRAGMENTE)
    medie = sum(len(f["text"]) for f in FRAGMENTE) / total
    raritate = {}
    for cuvant in cautate:
        aparitii = sum(cuvant in f["cuvinte"] for f in FRAGMENTE)
        raritate[cuvant] = math.log(1 + (total - aparitii + 0.5) / (aparitii + 0.5))

    def scor(fragment):
        lungime = 1.2 * (0.5 + 0.5 * len(fragment["text"]) / medie)  # fragmentele scurte și clare câștigă
        return sum(raritate[c] * fragment["cuvinte"][c] * 2.2 / (fragment["cuvinte"][c] + lungime)
                   for c in cautate)

    gasite = [f for f in sorted(FRAGMENTE, key=scor, reverse=True)[:FRAGMENTE_AFISATE] if scor(f) > 0]
    if not gasite:
        return "Nu am găsit nimic. Încearcă alte cuvinte."
    return "\n\n".join(f"[{f['fisier']}, pagina PDF {f['pagina']}]\n{f['text']}" for f in gasite)


# Funcțiile pe care le poate cere modelul (arata_pasajul e tratată direct în bucla agentului). O unealtă nouă se adaugă aici
# și se descrie în INSTRUCTIUNI.
def mpa_in_bar(valoare):
    """Transformă presiunea din MPa în bar."""
    valoare = float(valoare)
    return valoare * 10


def bar_in_mpa(valoare):
    """Transformă presiunea din bar în MPa."""
    valoare = float(valoare)
    return valoare / 10


UNELTE = {"calculator": calculator, "cauta_in_cursuri": cauta_in_cursuri, "mpa_in_bar": mpa_in_bar, "bar_in_mpa": bar_in_mpa}


# ---------- Unealta: grinzi (Rezistența materialelor) ----------

E = 200_000  # modulul de elasticitate al oțelului, MPa

# Profile I (GOST 8239): nume, Wx în cm³, Ix în cm⁴.
# Compară valorile cu tabelul de la curs înainte de un proiect.
PROFILE = [
    ("I10", 39.7, 198), ("I12", 58.4, 350), ("I14", 81.7, 572),
    ("I16", 109, 873), ("I18", 143, 1290), ("I20", 184, 1840),
    ("I22", 232, 2550), ("I24", 289, 3460), ("I27", 371, 5010),
    ("I30", 472, 7080), ("I33", 597, 9840), ("I36", 743, 13380),
    ("I40", 953, 19062), ("I45", 1231, 27696), ("I50", 1589, 39727),
    ("I55", 2035, 55962), ("I60", 2560, 76806),
]


def grinda_simpla(q, L):
    """q în kN/m, L în m. Întoarce V_A, V_B (kN) și Mmax (kN·m)."""
    V = q * L / 2
    return V, V, q * L**2 / 8


def grinda_consola(P, L, a):
    """P în kN, L = distanța A-B, a = consola, în m. V_A este în jos."""
    M = P * a
    V_A = M / L
    return V_A, P + V_A, M


def wx_necesar(M, sigma_a):
    """M în kN·m, sigma_a în MPa. Întoarce Wx în cm³."""
    return M * 1000 / sigma_a


def alege_profil(wx):
    """Primul profil cu Wx cel puțin egal cu cel cerut, sau None."""
    for profil in PROFILE:
        if profil[1] >= wx:
            return profil
    return None


def sageata_simpla(q, L, Ix):
    """Săgeata la mijloc, în mm."""
    return 5 * q * (L * 1000) ** 4 / (384 * E * Ix * 10_000)


def sageata_consola(P, L, a, Ix):
    """Săgeata la capătul consolei, în mm."""
    forta, l_mm, a_mm = P * 1000, L * 1000, a * 1000
    return forta * a_mm**2 * (l_mm + a_mm) / (3 * E * Ix * 10_000)


def nr(x, zecimale=2):
    """Scrie numărul cu virgulă, ca în caiet."""
    return f"{x:.{zecimale}f}".replace(".", ",")


def citeste(intrebare):
    """Cere un număr mai mare ca zero. Acceptă și virgula: 3,5."""
    while True:
        try:
            x = float(input(intrebare).strip().replace(",", "."))
            if 0 < x < float("inf"):
                return x
        except ValueError:
            pass
        print("  Scrie un număr mai mare ca zero, de exemplu 3 sau 3,5")


def rezolva_grinda(tip, L, q=None, a=None, P=None, sigma_a=120):
    """tip 1: două reazeme cu q; tip 2: consolă cu P la capăt. Întoarce rezolvarea ca text."""
    tip = str(tip)
    if tip not in ("1", "2"):
        raise ValueError("tip trebuie să fie 1 sau 2")
    date = {"L": L, "sigma_a": sigma_a, **({"q": q} if tip == "1" else {"a": a, "P": P})}
    for nume, x in date.items():
        if x is None or not 0 < float(x) < float("inf"):
            raise ValueError(f"lipsește sau e greșită valoarea: {nume}")
    L, sigma_a = float(L), float(sigma_a)
    if tip == "1":
        q = float(q)
        V_A, V_B, M = grinda_simpla(q, L)
        sens, loc = "în sus", "la mijloc"
    else:
        a, P = float(a), float(P)
        V_A, V_B, M = grinda_consola(P, L, a)
        sens, loc = "în jos", "în B, cu minus pe diagramă"
    wx = wx_necesar(M, sigma_a)
    linii = [f"1. V_A  = {nr(V_A)} kN ({sens})",
             f"2. V_B  = {nr(V_B)} kN (în sus)",
             f"3. Mmax = {nr(M)} kN·m ({loc})",
             f"4. Wx necesar = {nr(wx)} cm³"]
    profil = alege_profil(wx)
    if profil is None:
        return "\n".join(linii + ["5. Niciun profil din tabel nu ajunge."])
    nume, w, ix = profil
    linii += [f"5. Profil: {nume}, Wx = {nr(w, 1)} cm³",
              f"6. Tensiunea = {nr(M * 1000 / w, 1)} MPa <= {nr(sigma_a, 1)} MPa, rezistă"]
    if tip == "1":
        linii.append(f"7. Săgeata la mijloc = {nr(sageata_simpla(q, L, ix))} mm")
    else:
        linii.append(f"7. Săgeata la capătul consolei = {nr(sageata_consola(P, L, a, ix))} mm")
    return "\n".join(linii)


def comanda_grinda():
    """Întreabă datele pe rând. Merge și fără Ollama."""
    print("1 = două reazeme, sarcină q pe toată lungimea")
    print("2 = consolă, forță P la capăt")
    tip = input("Alege 1 sau 2: ").strip()
    while tip not in ("1", "2"):
        tip = input("Scrie 1 sau 2: ").strip()
    date = {"L": citeste("Distanța A-B, în m: ")}
    if tip == "1":
        date["q"] = citeste("Sarcina q, în kN/m: ")
    else:
        date["a"] = citeste("Lungimea consolei, în m: ")
        date["P"] = citeste("Forța P, în kN: ")
    date["sigma_a"] = citeste("Tensiunea admisibilă, în MPa (de ex. 120): ")
    print("\nREZOLVARE")
    print(rezolva_grinda(tip, **date))


UNELTE["grinda"] = rezolva_grinda


# ---------- Agentul ----------

def ruleaza_agentul(mesaje, model):
    """Bucla agentului. 'mesaje' este memoria conversației."""
    intrebare = mesaje[-1]["content"]
    pasaje = []  # tot ce am găsit în PDF-uri pentru întrebarea asta
    unelte_folosite = 0
    trimis_inapoi = False
    raspunsuri_goale = 0
    for _ in range(PASI_MAXIMI):
        print("   [mă gândesc...]", flush=True)
        start = time.time()
        text = intreaba_modelul(mesaje, model)
        print(f"   [gata în {time.time() - start:.0f} secunde]")
        if not text:  # răspuns gol: mai încercăm o dată
            raspunsuri_goale += 1
            if raspunsuri_goale == 2:
                return "Modelul a trimis de două ori un răspuns gol. Reformulează întrebarea."
            continue
        mesaje.append({"role": "assistant", "content": text})

        cerere = gaseste_cererea(text)
        if cerere is None and unelte_folosite == 0 and FRAGMENTE and not trimis_inapoi:
            # a răspuns din memorie: îl trimitem o dată să caute în PDF-uri
            trimis_inapoi = True
            print("   [nu a căutat în PDF-uri, îl trimit să caute]")
            mesaje.append({"role": "user", "content": CERE_CAUTAREA})
            continue
        if cerere is None:  # nu mai cere unelte, deci acesta e răspunsul final
            if pasaje:
                print("   [pasajele găsite în PDF]\n" + "\n\n".join(pasaje) + "\n")
                text += "\n   [ATENȚIE: text scris de model. Verifică valorile în pasajele de mai sus.]"
            elif unelte_folosite == 0:
                text += "\n   [ATENȚIE: răspuns din memoria modelului, nu din PDF-uri.]"
            return text
        nume, argumente = cerere
        unelte_folosite += 1

        if nume == "arata_pasajul":
            pasaj = alege_pasajul(argumente, pasaje)
            if pasaj:  # răspunsul vine direct din PDF, modelul nu îl poate modifica
                return f"Am găsit în PDF:\n\n{pasaj}\n\n   [text copiat de program direct din PDF]"
            rezultat = f"Eroare: alege un număr de la 1 la {len(pasaje)}." if pasaje else "Eroare: caută întâi."
        elif nume == "cauta_in_cursuri" and isinstance(argumente, dict) and "cuvinte" in argumente:
            # căutăm și după întrebarea studentului, nu doar după cuvintele alese de model
            rezultat = ruleaza_unealta(nume, {"cuvinte": f"{argumente['cuvinte']} {intrebare}"})
            if rezultat.startswith("["):
                noi = [p for p in rezultat.split("\n\n") if p not in pasaje]
                pasaje += noi
                rezultat = "\n\n".join(f"PASAJUL {pasaje.index(p) + 1} {p}" for p in noi) or "Nimic nou."
                rezultat += ('\n\nCare pasaj răspunde la întrebare? Răspunde DOAR cu: '
                             '{"unealta": "arata_pasajul", "argumente": {"numar": N}}')
        else:
            rezultat = ruleaza_unealta(nume, argumente)

        scurt = rezultat if len(rezultat) < 200 else f"{len(rezultat)} caractere"
        print(f"   [unealtă] {nume}({argumente}) -> {scurt}")
        if nume == "grinda" and not rezultat.startswith("Eroare"):
            # rezultatul vine direct din program, modelul nu îl poate modifica
            return f"Rezolvare (date folosite: {argumente}):\n{rezultat}"
        mesaje.append({"role": "user", "content": f"Rezultatul uneltei {nume}: {rezultat}"})
    return "M-am oprit: prea mulți pași fără un răspuns final."


def alege_pasajul(argumente, pasaje):
    try:
        numar = int(argumente["numar"])
    except (KeyError, TypeError, ValueError):
        return None
    return pasaje[numar - 1] if 1 <= numar <= len(pasaje) else None


def gaseste_cererea(text):
    """Caută în text un JSON de forma {"unealta": ..., "argumente": ...}."""
    for pozitie, caracter in enumerate(text):
        if caracter != "{":
            continue
        try:
            obiect, _ = json.JSONDecoder().raw_decode(text[pozitie:])
        except json.JSONDecodeError:
            continue
        if "unealta" in obiect:
            return obiect["unealta"], obiect.get("argumente", {})
    return None


def ruleaza_unealta(nume, argumente):
    """Erorile se întorc la model ca text, ca să poată încerca din nou."""
    if nume not in UNELTE:
        return f"Eroare: unealta '{nume}' nu există."
    try:
        return str(UNELTE[nume](**argumente))
    except Exception as eroare:
        return f"Eroare: {eroare}"


def intreaba_modelul(mesaje, model):
    """Trimite conversația la Ollama și afișează gândirea modelului pe măsură ce vine."""
    corp = {
        "model": model,
        "messages": mesaje,
        "stream": True,
        "think": True,
        # num_ctx: cât text ține minte (mai mult = mai multă memorie video)
        # num_predict: limita unui răspuns, ca să nu gândească la nesfârșit
        "options": {"num_ctx": 6144, "num_predict": 2000},
    }
    cerere = urllib.request.Request(
        ADRESA, data=json.dumps(corp).encode("utf-8"), headers={"Content-Type": "application/json"}
    )
    text = ""
    motiv = None
    with urllib.request.urlopen(cerere, timeout=600) as raspuns:
        for linie in raspuns:  # fiecare linie este o bucată din răspuns
            bucata = json.loads(linie)
            if "error" in bucata:
                raise RuntimeError(bucata["error"])
            parte = bucata.get("message", {})
            print(parte.get("thinking") or "", end="", flush=True)
            text += parte.get("content") or ""
            motiv = bucata.get("done_reason", motiv)
    print()
    text = text.strip()
    if not text:
        print(f"   [răspuns gol; motiv: {motiv}]")
    return text


def main():
    model = sys.argv[1] if len(sys.argv) > 1 else MODEL
    FRAGMENTE.extend(incarca_cursurile(FOLDER_CURSURI))
    istoric = []  # doar întrebările și răspunsurile, fără fragmentele lungi din PDF
    print(f"Agent de studiu ({model}). Scrie 'grinda' pentru grinzi sau 'iesire' ca să închizi.")
    while True:
        try:
            intrebare = input("\nTu: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if intrebare.lower() in ("iesire", "ieșire"):
            break
        if not intrebare:
            continue
        if intrebare.lower() in ("grinda", "grindă"):
            try:
                comanda_grinda()
            except (EOFError, KeyboardInterrupt):
                print("\nAm oprit calculul.")
            continue
        intrebarea = {"role": "user", "content": intrebare}
        mesaje = [{"role": "system", "content": INSTRUCTIUNI}, *istoric[-6:], intrebarea]
        try:
            raspuns = ruleaza_agentul(mesaje, model)
            print("Agent:", raspuns)
            istoric += [intrebarea, {"role": "assistant", "content": raspuns}]
        except KeyboardInterrupt:
            print("\nAm oprit răspunsul. Poți pune altă întrebare.")
        except urllib.error.HTTPError as eroare:
            print("Eroare de la Ollama:", eroare.read().decode("utf-8", "replace"))
            print(f"Dacă lipsește modelul, rulează: ollama pull {model}")
        except RuntimeError as eroare:
            print("Eroare de la Ollama:", eroare)
        except OSError:
            print("Nu pot vorbi cu Ollama. Verifică dacă aplicația Ollama este pornită.")
    print("\nLa revedere!")


if __name__ == "__main__":
    main()
