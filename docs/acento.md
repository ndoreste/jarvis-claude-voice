# Jarvis con acento canario

Los asistentes de voz suelen probarse con un español «de manual». Yo soy de Gran Canaria: **seseo** (no distingo la s de la c y la z), **aspiro la s final** («lo do aviso» por «los dos avisos») y uso palabras que Whisper no espera (guagua, ahorita, chacho…). Esta página cuenta cómo medí cuánto le costaba a Jarvis entenderme y qué cambié para que me entienda mejor, con datos.

> No he reentrenado Whisper (todavía). Lo que hay es una **adaptación por capas**: medir con mi voz, elegir el modelo y el dispositivo que mejor me entienden, darles mi vocabulario y hacer que el código compare las órdenes por cómo suenan. El último paso, entrenar Whisper con mi voz, queda descrito al final.

## 1. Medir antes de tocar nada

Preparé [40 frases](frases-acento.md) que cubren lo que más falla con este acento: seseo («cierra», «cita», «hazlo», «zumo»), s final («los dos avisos»), órdenes cortas («pausa», «silencio»), nombres propios (Skool, VirtualBox, Imperio Agéntico), canarismos («chacho, ¿a qué hora pasa la guagua?») y frases largas.

Las leí con el **diagnóstico de voz** de Jarvis encendido (10 minutos; guarda el audio de lo que oye y se borra solo) y pasé los 41 audios por cinco configuraciones con [`scripts/medir-acento.py`](../scripts/medir-acento.py). La medida es el porcentaje de palabras mal (WER), y también el WER sin contar como error escribir «sumo» por «zumo», para separar el seseo del resto.

| Modelo de Whisper | Dónde | Palabras mal | Sin contar el seseo | Tiempo por frase |
|---|---|---|---|---|
| `base` (despertar) | CPU, con vocabulario | 36,8 % | 33,1 % | 0,69 s |
| `small` (conversación, antes) | NPU, sin vocabulario | 19,1 % | 18,1 % | 0,38 s |
| **`small` (conversación, ahora)** | **Gráfica, con vocabulario** | **15,7 %** | **14,7 %** | **0,42 s** |
| `small` | CPU, con vocabulario | 13,7 % | 12,7 % | 1,77 s |
| `medium` | CPU, con vocabulario | 9,4 % | 8,4 % | 4,31 s |

Lo que enseñaron los datos, y que no esperaba:

- **El seseo casi no influye en el resultado.** Quitarlo de la cuenta solo mejora un punto. Whisper oye bien la palabra y la escribe con s; un modelo de lenguaje la entiende igual.
- **Lo que de verdad falla son otras cosas:** la «p» suave al principio («Pon mi Mix» salía «Con mi mix» u «Homimix»), «el tres de diciembre» salía «el 13» (y por eso Jarvis no encontraba una cita), los nombres propios («Skool» salía «SQL» o «escuro») y los canarismos raros («un fisco más alto» no lo entendió ningún modelo).
- **El vocabulario inicial pesa mucho**, y la NPU no lo admite. El mismo `small` en la gráfica y con vocabulario acierta Jarvis, Skool, Imperio Agéntico, Visual Studio Code y guagua. Es una quinta parte menos de fallos por 0,04 s más.
- **`medium` me entiende el doble de bien** (acierta «el 3» y «en Telde»), pero en la CPU tarda 4 s por frase: demasiado para una conversación.

## 2. Lo que cambié

**a) Whisper en la gráfica y con mi vocabulario.** La conversación pasó de la NPU a la gráfica (`OpenVinoWhisper(..., ("GPU", "NPU", "CPU"))` en `openjarvis-overlay/src/openjarvis/speech/faster_whisper.py`), donde sí admite el `initial_prompt`. Las palabras de mi zona y de mi forma de hablar van en `data/usuario.toml` (`vocabulario_voz`), no en el código.

**b) El cerebro sabe cómo hablo.** La clave `acento` de `data/usuario.toml` se añade al prompt de Sonnet: que seseo, que aspiro la s, y qué significan guagua, ahorita, fisco, chacho, ños, cholas o enyesque. Así interpreta «Sierra WhatsApp» como «Cierra WhatsApp» sin corregirme ni comentarlo, y escribe bien la palabra en las acciones.

**c) El oyente compara las órdenes por cómo suenan.** Hay decisiones que toma el código sin preguntar al modelo: si una frase sin «Jarvis» es una orden para él, si le estás pidiendo que pare, si has dicho «sí». Ahí, «Sierra la música» no coincidía con «cierra». Ahora `sound_key` (en `bin/escucha.py`) reduce cada palabra a cómo suena con este acento antes de comparar:

| Regla | Ejemplo |
|---|---|
| ce, ci y z suenan como s | «sierra» = «cierra», «silensio» = «silencio» |
| ll suena como y | «caya» = «calla» |
| b = v | «bamos» = «vamos» |
| la h no suena | «aslo» = «hazlo» |
| la s final se aspira | «vamo» = «vamos», «aviso» = «avisos» |

Lo usan `is_order`, las órdenes de parar, las órdenes cortas tras el nombre («Jarvis, pausa») y la respuesta a «¿Es a mí?». Hay pruebas fijas en `tests/test_frases.py` (`test_seseo_canario`).

## 3. Adáptalo a tu acento

1. Rellena `acento` y `vocabulario_voz` en `data/usuario.toml` ([plantilla](../config/usuario.example.toml)). Si tu acento tiene otras reglas (por ejemplo, la r y la l en Andalucía o el Caribe), añádelas a `sound_key`.
2. Escribe tus propias frases: órdenes que das a menudo, nombres que usas y las palabras que notas que falla.
3. Crea `data\diagnostico-voz.txt`, lee las frases sin decir «Hola Jarvis» y copia los `.wav` de `data\diagnostico-voz\` antes de que pasen los 10 minutos (al acabar se borran).
4. Escribe en un `.txt` el texto de cada audio, uno por línea y en orden (`-` para uno que no quieras contar; a veces una frase larga sale en dos trozos o dos cortas en uno, así que escucha los audios dudosos). Con la API de Jarvis en marcha, ejecuta desde tu carpeta `jarvis`:
   ```powershell
   src\.venv\Scripts\python.exe <repo>\scripts\medir-acento.py <carpeta con los wav> <referencias.txt>
   ```
   Compara `base` y `small` por la API (lo que usa Jarvis), `small` en la gráfica y `small` y `medium` en la CPU, y deja el detalle frase a frase en `resultados.json`.
5. Quédate con el modelo y el dispositivo que menos fallen con un tiempo que aguantes en una conversación (para mí, por debajo de ~0,6 s), y borra los audios.

## 4. Lo siguiente

- **`medium` en la gráfica** (OpenVINO): debería quedarse en ~1 s por frase con la mitad de fallos. Hay que descargar el modelo (~800 MB) y repetir la medida.
- **Entrenar Whisper con mi voz.** Con 30–60 minutos de audio transcrito se puede ajustar `small` a un acento concreto. Necesita una gráfica NVIDIA (alquilada unas horas) y convertir después el modelo para OpenVINO. Tiene sentido si, tras lo anterior, sigue fallando con las palabras que más uso.

Privacidad: los audios de la medida se guardaron solo en el PC, se borraron al terminar y en el log quedó solo el resumen. Lo que el micro oye sin «Jarvis» sigue sin guardarse.
