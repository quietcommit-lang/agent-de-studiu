# Agent de studiu

Un agent AI scris în Python, care rulează local și gratuit, fără cheie API. Răspunde la întrebări din cursuri și normative în PDF și face calcule.

## Ce face

- **Caută în PDF-uri** și arată pasajul original, cu fișierul și pagina.
- **Calculează** cu o unealtă separată, nu „din mintea” modelului.
- **Decide singur** ce unealtă folosește pentru fiecare întrebare.

## Exemplu

```
Tu: Care e adâncimea minimă de pozare a conductelor de gaze subterane?
   [unealtă] cauta_in_cursuri({'cuvinte': 'adâncime minimă conducte gaze subterane'})
Agent: Am găsit în PDF:
[NCM_G.05.01-2014.pdf, pagina PDF 11]
5.2.1 Adîncimea de pozare a conductelor de gaze se va prevedea de cel puţin 0,8 m ...
```
## Calculator de grinzi

Scrie `grinda` la `Tu:` și răspunde la întrebări. Calculează reacțiunile, momentul maxim, profilul I, tensiunea și săgeata. Merge și fără Ollama.

Tipuri de grinzi: pe două reazeme cu sarcină uniform distribuită, sau cu consolă și forță la capăt. Verifică valorile profilelor cu tabelul de la curs.
## Instalare (Windows)

1. Instalează [Python](https://www.python.org/downloads/) și [Ollama](https://ollama.com/download).
2. Descarcă modelul (aproximativ 5 GB):
   ```
   ollama pull qwen3:8b
   ```
3. Instalează biblioteca pentru PDF-uri:
   ```
   py -m pip install -r requirements.txt
   ```
4. Creează folderul `cursuri` lângă `agent.py` și pune PDF-urile în el.
5. Pornește agentul:
   ```
   py agent.py
   ```

Testat pe o placă video RTX 3070, cu 8 GB de memorie.

## Cum funcționează

1. Modelul primește întrebarea și descrierea uneltelor.
2. Dacă are nevoie de o unealtă, scrie o cerere în format JSON.
3. Programul rulează unealta și îi trimite rezultatul.
4. Pașii se repetă până când există un răspuns.

Căutarea taie PDF-urile pe puncte numerotate și ordonează pasajele cu metoda BM25. Tratează la fel scrierea veche și cea nouă (adîncime / adâncime).

## Ce am învățat

La început, modelul rezuma singur pasajele găsite și încurca valorile: găsea pagina corectă, dar atribuia greșit adâncimile. Acum modelul doar alege pasajul, iar programul îl copiază direct din PDF, deci cifrele nu mai pot fi modificate.

## Limite

- Modelul poate alege pasajul greșit. Verifică sursa înainte de a folosi valorile într-un proiect.
- Coloanele tabelelor se pot amesteca la citirea PDF-ului.
- PDF-urile scanate, fără text, nu pot fi citite.

Proiect de învățare, realizat cu ajutorul lui Claude.
