"""Edição profissional dos cortes.

- Transcrição da fala (faster-whisper, roda no computador, sem custo)
- Legenda animada palavra por palavra e título no vídeo (arquivo .ass)
- Zoom no auge, flash depois do gancho, barra de progresso, áudio e cor

O modelo de voz é baixado uma vez (~145 MB) para a pasta "modelos".
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request

import cortador as c

AQUI = os.path.dirname(os.path.abspath(__file__))
PASTA_MODELOS = os.path.join(AQUI, "modelos")
MODELO_VOZ = "base"
REPO_MODELO = f"Systran/faster-whisper-{MODELO_VOZ}"
ARQUIVOS_MODELO = ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]
FONTE = "Poppins ExtraBold"
LARGURA, ALTURA = 1080, 1920

_modelo = None
_trava = threading.Lock()


# ---------------------------------------------------------------- modelo de voz

def voz_instalada():
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def _pasta_modelo():
    return os.path.join(PASTA_MODELOS, f"faster-whisper-{MODELO_VOZ}")


def modelo_baixado():
    return all(os.path.isfile(os.path.join(_pasta_modelo(), a)) for a in ARQUIVOS_MODELO)


def _baixar_arquivo(url, destino, ao_avancar):
    """Download com retomada: se cair, continua de onde parou."""
    parcial = destino + ".part"
    for tentativa in range(1, 8):
        feito = os.path.getsize(parcial) if os.path.exists(parcial) else 0
        req = urllib.request.Request(url, headers={"User-Agent": "cortador-de-lives"})
        if feito:
            req.add_header("Range", f"bytes={feito}-")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if feito and r.status != 206:      # servidor ignorou a retomada
                    feito = 0
                total = feito + int(r.headers.get("Content-Length") or 0)
                with open(parcial, "ab" if feito else "wb") as f:
                    while True:
                        bloco = r.read(256 * 1024)
                        if not bloco:
                            break
                        f.write(bloco)
                        feito += len(bloco)
                        ao_avancar(feito, total)
            os.replace(parcial, destino)
            return
        except OSError:
            if tentativa == 7:
                raise
            time.sleep(5 * tentativa)


def baixar_modelo(progresso=None, mensagem=None):
    if modelo_baixado():
        return _pasta_modelo()
    os.makedirs(_pasta_modelo(), exist_ok=True)
    tamanhos = {"model.bin": 145e6}
    feitos = {}
    inicio = time.time()

    def avancou(nome, feito, total):
        feitos[nome] = feito
        if total:
            tamanhos[nome] = total
        soma, tot = sum(feitos.values()), max(sum(tamanhos.values()), 1)
        if progresso:
            progresso(min(soma / tot, 0.99))
        if mensagem:
            vel = soma / max(time.time() - inicio, 0.5)
            mensagem(c.texto_download({"downloaded_bytes": soma, "total_bytes": tot, "speed": vel,
                                       "eta": (tot - soma) / vel if vel else None}))

    for nome in ARQUIVOS_MODELO:
        destino = os.path.join(_pasta_modelo(), nome)
        if os.path.isfile(destino):
            feitos[nome] = tamanhos[nome] = os.path.getsize(destino)
            continue
        url = f"https://huggingface.co/{REPO_MODELO}/resolve/main/{nome}"
        _baixar_arquivo(url, destino, lambda f, t, n=nome: avancou(n, f, t))
    return _pasta_modelo()


def carregar_modelo(progresso=None, mensagem=None):
    global _modelo
    with _trava:
        if _modelo is None:
            from faster_whisper import WhisperModel
            caminho = baixar_modelo(progresso, mensagem)
            _modelo = WhisperModel(caminho, device="cpu", compute_type="int8")
        return _modelo


def transcrever(arquivo, inicio, fim, progresso=None):
    """Palavras faladas em [inicio, fim] do arquivo: lista de (ini, fim, palavra),
    com tempos no relógio do arquivo."""
    modelo = carregar_modelo()
    # o ffmpeg entrega o áudio já pronto (16 kHz, mono, float): assim não dependemos
    # do decodificador interno do faster-whisper, que quebra com versões novas do "av"
    r = subprocess.run([c.FFMPEG, "-v", "error", "-ss", f"{inicio:.2f}", "-t", f"{fim - inicio:.2f}",
                        "-i", arquivo, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                       capture_output=True, creationflags=c._NO_WINDOW)
    import numpy as np
    audio = np.frombuffer(r.stdout, dtype=np.float32)
    palavras = []
    if audio.size < 1600:      # menos de 0,1 s de áudio
        return palavras
    # vad_filter=False: o filtro de silêncio precisa do onnxruntime, que não
    # existe para todas as versões do Python; as pausas já são tratadas antes.
    segmentos, _info = modelo.transcribe(audio, language="pt", word_timestamps=True,
                                         vad_filter=False, condition_on_previous_text=False)
    duracao = max(fim - inicio, 0.1)
    for seg in segmentos:
        for w in seg.words or []:
            texto = w.word.strip()
            if texto:
                palavras.append((float(inicio + w.start), float(inicio + w.end), texto))
        if progresso:
            progresso(min(seg.end / duracao, 1.0))
    return palavras


def texto_falado(palavras):
    return " ".join(p[2] for p in palavras).strip()


# ---------------------------------------------------------------- tempo de saída

def mapear(palavras, segmentos):
    """Leva as palavras (tempo do arquivo bruto) para o tempo do vídeo final,
    que é a junção dos segmentos na ordem (gancho primeiro, se houver)."""
    saida, desloc = [], 0.0
    for a, b in segmentos:
        for (ws, we, w) in palavras:
            if a - 0.05 <= ws < b:
                saida.append((desloc + max(0.0, ws - a), desloc + min(b, we) - a, w))
        desloc += b - a
    return saida


def tempo_no_final(t_bruto, segmentos):
    """Onde o instante t (relógio do bruto) cai no vídeo final (último segmento que o contém)."""
    desloc, achado = 0.0, None
    for a, b in segmentos:
        if a <= t_bruto < b:
            achado = desloc + (t_bruto - a)
        desloc += b - a
    return achado


# ---------------------------------------------------------------- legendas (.ass)

def _ts(s):
    s = max(0.0, s)
    return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"


def _limpar(t):
    return re.sub(r"[{}\\]", "", str(t)).strip()


def _blocos(palavras, max_palavras=3, max_chars=18):
    blocos, atual = [], []
    for p in palavras:
        if atual:
            n_chars = sum(len(x[2]) + 1 for x in atual) + len(p[2])
            pausa = p[0] - atual[-1][1]
            fim_frase = atual[-1][2][-1:] in ".?!"
            if len(atual) >= max_palavras or n_chars > max_chars or pausa > 0.6 or fim_frase:
                blocos.append(atual)
                atual = []
        atual.append(p)
    if atual:
        blocos.append(atual)
    return blocos


def quebrar_titulo(titulo, largura=18, linhas=3):
    palavras, saida, linha = _limpar(titulo).upper().split(), [], ""
    for w in palavras:
        if linha and len(linha) + 1 + len(w) > largura:
            saida.append(linha)
            linha = w
        else:
            linha = (linha + " " + w).strip()
    if linha:
        saida.append(linha)
    return saida[:linhas]


POSICOES = {
    # formato: (y do título, alinhamento do título, y da legenda)
    "camera": (720, 5, 1450),
    "desfocado": (330, 5, 1500),
    "barras": (420, 5, 1480),
    "centro": (230, 8, 1420),
}


def montar_ass(caminho, palavras, duracao, formato, titulo="", marca="", legenda=True):
    y_tit, an_tit, y_leg = POSICOES.get(formato, POSICOES["desfocado"])
    amarelo, branco = "&H0000E5FF&", "&H00FFFFFF&"
    linhas = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {LARGURA}", f"PlayResY: {ALTURA}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Legenda,{FONTE},84,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,7,3,5,60,60,0,1",
        f"Style: Titulo,{FONTE},72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,3,16,0,5,60,60,0,1",
        f"Style: Marca,{FONTE},34,&H50FFFFFF,&H50FFFFFF,&H64000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,9,40,40,40,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    fim = _ts(duracao + 0.5)
    tit = quebrar_titulo(titulo) if titulo else []
    if tit:
        linhas.append(f"Dialogue: 2,{_ts(0)},{fim},Titulo,,0,0,0,,{{\\an{an_tit}\\pos(540,{y_tit})}}"
                      + "\\N".join(tit))
    if marca:
        linhas.append(f"Dialogue: 1,{_ts(0)},{fim},Marca,,0,0,0,,{_limpar(marca)}")
    if legenda:
        eventos = []
        for bloco in _blocos(palavras):
            textos = [_limpar(p[2]).upper() for p in bloco]
            for k, (ini, fim_p, _w) in enumerate(bloco):
                ate = bloco[k + 1][0] if k + 1 < len(bloco) else fim_p + 0.15
                partes = []
                for j, txt in enumerate(textos):
                    if j == k:
                        partes.append(f"{{\\c{amarelo}\\fscx112\\fscy112}}{txt}{{\\c{branco}\\fscx100\\fscy100}}")
                    else:
                        partes.append(txt)
                eventos.append([ini, ate, " ".join(partes)])
        # nunca dois blocos na tela ao mesmo tempo: cada um termina quando o próximo começa
        eventos.sort(key=lambda e: e[0])
        for k in range(len(eventos) - 1):
            eventos[k][1] = min(eventos[k][1], eventos[k + 1][0])
        for ini, ate, texto in eventos:
            if ate - ini >= 0.04:
                linhas.append(f"Dialogue: 0,{_ts(ini)},{_ts(ate)},Legenda,,0,0,0,,"
                              f"{{\\an5\\pos(540,{y_leg})}}" + texto)
    with open(caminho, "w", encoding="utf-8") as f:
        f.write("\n".join(linhas) + "\n")


# ---------------------------------------------------------------- efeitos (filtros do ffmpeg)

def expressao_zoom(inicio, fim, forca=0.12, rampa=0.3):
    """Fator de zoom ao longo do tempo: sobe no início do auge, desce no fim."""
    a, b = inicio, fim
    return (f"if(lt(t,{a:.2f}),1,if(lt(t,{a + rampa:.2f}),1+{forca}*(t-{a:.2f})/{rampa},"
            f"if(lt(t,{b:.2f}),{1 + forca},if(lt(t,{b + rampa:.2f}),{1 + forca}-{forca}*(t-{b:.2f})/{rampa},1))))")
