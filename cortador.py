"""Motor do Cortador de Lives: baixa, analisa e corta VODs da Twitch."""
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

import numpy as np
import imageio_ffmpeg
import yt_dlp
from yt_dlp.utils import download_range_func

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
PASTA_BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cortes")

# Esconde a janela preta do ffmpeg no Windows
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

GQL_URL = "https://gql.twitch.tv/gql"
GQL_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
GQL_HASH_COMENTARIOS = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"


class Cancelado(Exception):
    pass


# ---------------------------------------------------------------- plataformas
# Cada vídeo é identificado por uma "chave": só números para a Twitch
# (ex.: 2345678901) e "yt-" + id para o YouTube (ex.: yt-dQw4w9WgXcQ).

def eh_youtube(chave):
    return str(chave).startswith("yt-")


def url_da_chave(chave):
    if eh_youtube(chave):
        return f"https://www.youtube.com/watch?v={chave[3:]}"
    return f"https://www.twitch.tv/videos/{chave}"


def link_no_tempo(chave, segundos):
    s = int(segundos)
    if eh_youtube(chave):
        return f"https://www.youtube.com/watch?v={chave[3:]}&t={s}s"
    return f"https://www.twitch.tv/videos/{chave}?t={s // 3600}h{s % 3600 // 60}m{s % 60}s"


def _opcoes_base():
    """Opções comuns do yt-dlp. O YouTube exige um interpretador JavaScript
    (Deno), que vem instalado junto pelo requirements.txt."""
    o = {"quiet": True, "noprogress": True, "no_warnings": True, "ffmpeg_location": FFMPEG,
         # internet lenta ou instável: espera mais e tenta de novo antes de desistir
         "socket_timeout": 60, "retries": 15, "fragment_retries": 30,
         "extractor_retries": 5, "file_access_retries": 5, "continuedl": True}
    try:
        import deno
        caminho = deno.find_deno_bin()
        if caminho:
            o["js_runtimes"] = {"deno": {"path": caminho}}
    except Exception:
        pass
    return o


def _ydl(**extra):
    # O yt-dlp ignora "ffmpeg_location" ao checar se dá para baixar só um trecho
    # (bug conhecido: "Fixme: This may be wrong when --ffmpeg-location is used")
    # e procura o ffmpeg no PATH do Windows, onde ele não está. Por isso também
    # informamos o caminho no lugar onde essa checagem olha. É por thread, então
    # precisa ser feito aqui, na mesma thread que vai baixar.
    try:
        from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
        FFmpegPostProcessor._ffmpeg_location.set(FFMPEG)
    except Exception:
        pass
    o = _opcoes_base()
    o.update(extra)
    return yt_dlp.YoutubeDL(o)


# ---------------------------------------------------------------- link

LINK_INVALIDO = ("Link não reconhecido. Use um link da Twitch (twitch.tv/videos/123456789 ou "
                 "twitch.tv/nomedocanal) ou do YouTube (youtube.com/watch?v=..., youtu.be/... "
                 "ou youtube.com/@nomedocanal).")


def resolver_link(url, log):
    """Transforma o link colado na chave do vídeo. Para links de canal,
    pega o vídeo/live mais recente."""
    url = url.strip()
    # YouTube: vídeo
    m = re.search(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|live/|shorts/|embed/)|youtu\.be/)"
                  r"([A-Za-z0-9_-]{11})", url)
    if m:
        return "yt-" + m.group(1)
    # YouTube: canal
    m = re.search(r"youtube\.com/(@[A-Za-z0-9._-]+|channel/UC[A-Za-z0-9_-]+|c/[^/?#]+|user/[^/?#]+)", url)
    if m:
        return _ultima_live_youtube(m.group(1), log)
    # Twitch: vídeo
    m = re.search(r"twitch\.tv/(?:[^/]+/)?(?:videos?|v)/(\d+)", url)
    if m:
        return m.group(1)
    if re.fullmatch(r"\d{6,}", url):
        return url
    # Twitch: canal
    m = re.search(r"twitch\.tv/([A-Za-z0-9_]{3,25})/?(?:\?.*)?$", url)
    if not m:
        raise ValueError(LINK_INVALIDO)
    canal = m.group(1)
    log(f"Procurando o vídeo mais recente de {canal}…")
    with _ydl(extract_flat=True, playlistend=1) as ydl:
        info = ydl.extract_info(f"https://www.twitch.tv/{canal}/videos?filter=archives&sort=time",
                                download=False)
    entradas = [e for e in (info.get("entries") or []) if e]
    if not entradas:
        raise ValueError(f"O canal {canal} não tem vídeos salvos (VODs) disponíveis.")
    vid = re.search(r"(\d+)$", str(entradas[0].get("id") or entradas[0].get("url")))
    if not vid:
        raise ValueError("Não consegui identificar o vídeo mais recente do canal.")
    return vid.group(1)


def _ultima_live_youtube(caminho_canal, log):
    log("Procurando a live mais recente do canal…")
    with _ydl(extract_flat=True, playlistend=6) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/{caminho_canal}/streams", download=False)
    for e in [e for e in (info.get("entries") or []) if e]:
        if e.get("live_status") in ("is_live", "is_upcoming"):
            continue
        if e.get("id"):
            return "yt-" + e["id"]
    raise ValueError("Não encontrei nenhuma live encerrada nesse canal do YouTube.")


def info_video(chave):
    with _ydl() as ydl:
        info = ydl.extract_info(url_da_chave(chave), download=False)
    estado = info.get("live_status")
    if eh_youtube(chave):
        if estado == "is_live":
            raise ValueError("Essa live do YouTube ainda está no ar. O YouTube só deixa cortar depois "
                             "que ela termina: tente de novo alguns minutos após o fim.")
        if estado == "is_upcoming":
            raise ValueError("Essa live do YouTube ainda não começou.")
        if estado == "post_live":
            raise ValueError("O YouTube ainda está processando essa live. Tente de novo daqui a pouco.")
    jogo = info.get("game") or ""
    if not jogo and not eh_youtube(chave):
        jogo = _jogo_twitch(chave)
    return {
        "id": chave,
        "jogo": jogo,
        "tags": [str(x) for x in (info.get("tags") or [])][:20],
        "descricao": (info.get("description") or "")[:600],
        "plataforma": "YouTube" if eh_youtube(chave) else "Twitch",
        "titulo": info.get("title") or "Vídeo",
        "canal": info.get("uploader") or info.get("channel") or "",
        "duracao": float(info.get("duration") or 0),
        "ao_vivo": estado == "is_live",
    }


def _jogo_twitch(video_id):
    """Nome do jogo da VOD na Twitch (vazio se não der para saber)."""
    try:
        corpo = json.dumps({"query": 'query{video(id:"%s"){game{displayName}}}' % video_id}).encode()
        req = urllib.request.Request(GQL_URL, data=corpo, headers={
            "Client-Id": GQL_CLIENT_ID, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            dados = json.loads(r.read().decode())
        return ((((dados.get("data") or {}).get("video") or {}).get("game")) or {}).get("displayName") or ""
    except Exception:
        return ""


# ---------------------------------------------------------------- chat

def baixar_chat(chave, duracao, progresso, cancelado, pasta=None):
    """Lista de (segundo, texto) de cada mensagem do chat, ou None se não houver."""
    if eh_youtube(chave):
        return _chat_youtube(chave, duracao, progresso, cancelado, pasta)
    return _chat_twitch(chave, duracao, progresso, cancelado)


def _chat_youtube(chave, duracao, progresso, cancelado, pasta):
    """Baixa o replay do chat (só existe em lives encerradas com replay ligado)."""
    import tempfile
    pasta = pasta or tempfile.mkdtemp()
    destino = os.path.join(pasta, "chat")

    def gancho(d):
        if cancelado():
            raise Cancelado()
        if d.get("status") == "downloading" and d.get("fragment_count"):
            progresso((d.get("fragment_index") or 0) / d["fragment_count"])

    with _ydl(skip_download=True, writesubtitles=True, subtitleslangs=["live_chat"],
              outtmpl=destino + ".%(ext)s", progress_hooks=[gancho], overwrites=True) as ydl:
        ydl.extract_info(url_da_chave(chave), download=True)
    arquivos = glob.glob(destino + "*.live_chat.json")
    if not arquivos:
        return None
    tempos = []
    with open(arquivos[0], encoding="utf-8", errors="replace") as f:
        for linha in f:
            try:
                acao = json.loads(linha).get("replayChatItemAction") or {}
                ms = acao.get("videoOffsetTimeMsec")
                if ms is not None:
                    tempos.append((int(ms) / 1000, _texto_chat_youtube(acao)[:200]))
            except (ValueError, AttributeError, TypeError):
                continue
    for a in arquivos:
        try:
            os.remove(a)
        except OSError:
            pass
    return tempos or None


def _texto_chat_youtube(acao):
    for a in acao.get("actions") or []:
        item = ((a.get("addChatItemAction") or {}).get("item")) or {}
        msg = (item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer") or {})
        partes = []
        for r in ((msg.get("message") or {}).get("runs")) or []:
            if "text" in r:
                partes.append(r["text"])
            elif "emoji" in r:
                atalhos = r["emoji"].get("shortcuts") or []
                partes.append(atalhos[0] if atalhos else "")
        if partes:
            return "".join(partes)
    return ""


def _chat_twitch(video_id, duracao, progresso, cancelado):
    """Lista de (segundo, texto) de cada mensagem, ou None se a Twitch não permitir."""
    tempos, cursor, paginas = [], None, 0
    while True:
        if cancelado():
            raise Cancelado()
        variaveis = {"videoID": video_id}
        if cursor:
            variaveis["cursor"] = cursor
        else:
            variaveis["contentOffsetSeconds"] = 0
        corpo = json.dumps([{
            "operationName": "VideoCommentsByOffsetOrCursor",
            "variables": variaveis,
            "extensions": {"persistedQuery": {"version": 1, "sha256Hash": GQL_HASH_COMENTARIOS}},
        }]).encode()
        req = urllib.request.Request(GQL_URL, data=corpo, headers={
            "Client-Id": GQL_CLIENT_ID, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            dados = json.loads(r.read().decode())
        comentarios = (((dados[0].get("data") or {}).get("video") or {}).get("comments")) or None
        if comentarios is None:
            return None if not tempos else tempos
        arestas = comentarios.get("edges") or []
        for a in arestas:
            no = a.get("node") or {}
            t = no.get("contentOffsetSeconds")
            if t is not None:
                partes = ((no.get("message") or {}).get("fragments")) or []
                texto = "".join(str(f.get("text") or "") for f in partes)
                tempos.append((float(t), texto[:200]))
        paginas += 1
        if tempos and duracao:
            progresso(min(tempos[-1][0] / duracao, 1.0))
        if not arestas or not (comentarios.get("pageInfo") or {}).get("hasNextPage"):
            break
        cursor = arestas[-1].get("cursor")
        if not cursor or paginas > 20000:
            break
    return tempos


# ---------------------------------------------------------------- áudio

def _arquivo_baixado(destino):
    """Acha o arquivo final do yt-dlp (a extensão muda conforme o formato)."""
    todos = [a for a in glob.glob(destino + ".*") if not a.endswith((".part", ".ytdl", ".json"))]
    # ignora pedaços intermediários (ex.: video.f137.mp4) se o arquivo final existir
    candidatos = [a for a in todos if not re.search(r"\.f[\w-]+\.\w+$", a)] or todos
    if not candidatos:
        raise RuntimeError("O download terminou, mas não encontrei o arquivo baixado.")
    return max(candidatos, key=os.path.getsize)


def _mb(b):
    return f"{b / 1e6:.0f} MB" if b >= 1e7 else f"{b / 1e6:.1f} MB"


def texto_download(d):
    """Ex.: '23 MB de 67 MB · 1.2 MB/s · faltam 3 min'."""
    partes = []
    feito = d.get("downloaded_bytes") or 0
    total = d.get("total_bytes") or d.get("total_bytes_estimate")
    if total:
        partes.append(f"{_mb(feito)} de {_mb(total)}")
    elif feito:
        partes.append(_mb(feito))
    vel = d.get("speed")
    if vel:
        partes.append(f"{vel / 1e6:.1f} MB/s" if vel >= 1e6 else f"{vel / 1e3:.0f} kB/s")
    eta = d.get("eta")
    if eta:
        partes.append(f"faltam {int(eta) // 60} min" if eta >= 90 else f"faltam {int(eta)} s")
    return " · ".join(partes)


def baixar_audio(chave, pasta, progresso, cancelado, mensagem=None):
    def gancho(d):
        if cancelado():
            raise Cancelado()
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                progresso(d.get("downloaded_bytes", 0) / total)
            elif d.get("fragment_count"):
                progresso((d.get("fragment_index") or 0) / d["fragment_count"])
            if mensagem:
                mensagem(texto_download(d))

    destino = os.path.join(pasta, "audio")
    # só o volume importa na análise: no YouTube pega o áudio mais leve (~3x menor)
    formato = ("worstaudio[abr>=30]/worstaudio/bestaudio/worst" if eh_youtube(chave)
               else "audio_only/bestaudio/worst")
    # overwrites=False: se a internet cair, a próxima tentativa continua de onde parou
    with _ydl(format=formato, outtmpl=destino + ".%(ext)s", progress_hooks=[gancho],
              concurrent_fragment_downloads=4, overwrites=False) as ydl:
        ydl.extract_info(url_da_chave(chave), download=True)
    return _arquivo_baixado(destino)


def volume_por_segundo(arquivo, duracao, progresso, cancelado):
    """Decodifica o áudio e devolve o volume (dB) de cada segundo."""
    taxa = 4000
    proc = subprocess.Popen(
        [FFMPEG, "-v", "quiet", "-i", arquivo, "-ac", "1", "-ar", str(taxa), "-f", "s16le", "-"],
        stdout=subprocess.PIPE, creationflags=_NO_WINDOW)
    valores = []
    try:
        while True:
            bloco = proc.stdout.read(taxa * 2)
            if not bloco:
                break
            amostras = np.frombuffer(bloco[: len(bloco) // 2 * 2], dtype=np.int16).astype(np.float32)
            rms = float(np.sqrt(np.mean(amostras ** 2))) if amostras.size else 0.0
            valores.append(20 * np.log10(rms + 1.0))
            if len(valores) % 300 == 0:
                if cancelado():
                    raise Cancelado()
                if duracao:
                    progresso(min(len(valores) / duracao, 1.0))
    finally:
        proc.kill()
        proc.wait()
    return np.array(valores, dtype=np.float32)


# ---------------------------------------------------------------- análise

def _media_movel(x, janela):
    if janela <= 1 or len(x) == 0:
        return x.astype(np.float32)
    k = np.ones(int(janela), dtype=np.float32) / janela
    pad = int(janela) // 2
    xp = np.pad(x, (pad, int(janela) - pad - 1), mode="edge")
    return np.convolve(xp, k, mode="valid")


def _normalizar(x):
    desvio = float(np.std(x))
    return (x - float(np.median(x))) / desvio if desvio > 1e-6 else x * 0


def pontuar(volume, tempos_chat, n_segundos):
    """Mede a 'animação' de cada segundo combinando picos de volume e de chat."""
    n = int(n_segundos)
    vol = np.zeros(n, dtype=np.float32)
    vol[: min(n, len(volume))] = volume[:n]
    audio = _media_movel(vol, 3) - _media_movel(vol, 120)
    audio = _normalizar(audio)

    if tempos_chat:
        contagem = np.bincount(np.clip(np.array(tempos_chat, dtype=int), 0, n - 1),
                               minlength=n).astype(np.float32)
        chat = _media_movel(contagem, 10) - _media_movel(contagem, 300)
        chat = _normalizar(chat)
        # o chat reage alguns segundos depois do que aconteceu
        atraso = 6
        chat = np.concatenate([chat[atraso:], np.zeros(atraso, dtype=np.float32)])
        pont = 0.45 * audio + 0.55 * chat
    else:
        pont = audio
    return _media_movel(pont, 5)


def escolher_momentos(pontuacao, duracao_corte, quantidade):
    n = len(pontuacao)
    margem = 20
    ordem = np.argsort(pontuacao)[::-1]
    escolhidos = []
    for i in ordem:
        i = int(i)
        if i < margem or i > n - margem:
            continue
        if any(abs(i - j) < duracao_corte for j in escolhidos):
            continue
        escolhidos.append(i)
        if len(escolhidos) >= quantidade:
            break
    topo = float(pontuacao[escolhidos[0]]) if escolhidos else 1.0
    momentos = []
    for pico in escolhidos:
        inicio, fim = refinar_janela(pontuacao, pico, duracao_corte)
        momentos.append({
            "pico": pico, "inicio": inicio, "fim": fim,
            "forca": round(max(0.0, float(pontuacao[pico]) / topo) * 100) if topo > 0 else 0,
        })
    return momentos


def resumir_serie(pontuacao, pontos=600):
    n = len(pontuacao)
    if n == 0:
        return []
    passo = max(1, n // pontos)
    cortado = pontuacao[: n // passo * passo].reshape(-1, passo).max(axis=1)
    return {"passo": passo, "valores": [round(float(v), 2) for v in cortado]}


# ---------------------------------------------------------------- corte

CAM_ALTURA = 720            # câmera em cima: 1080x720
JOGO_ALTURA = 1920 - CAM_ALTURA  # jogo embaixo: 1080x1200
CAM_PROPORCAO = 1080 / CAM_ALTURA


def _zoom(expr, largura, altura):
    """Zoom variável no tempo: aumenta a imagem e recorta o centro no tamanho original."""
    return (f",scale=w='trunc({largura}*({expr})/2)*2':h='trunc({altura}*({expr})/2)*2':eval=frame,"
            f"crop={largura}:{altura},setsar=1")


def filtro_formato(formato, camera=None, foco_jogo=0.5, zoom=None):
    """Filtro que transforma [vc] (vídeo horizontal) em [v] (vertical 1080x1920).
    zoom: expressão do fator de zoom no tempo (aplicada ao jogo no formato câmera)."""
    if formato == "camera" and camera:
        x, y, w, h = (float(camera[k]) for k in ("x", "y", "w", "h"))
        prop_jogo = 1080 / JOGO_ALTURA
        fx = min(max(float(foco_jogo), 0.0), 1.0)
        return (f"[vc]split=2[c1][c2];"
                f"[c1]crop=iw*{w:.4f}:ih*{h:.4f}:iw*{x:.4f}:ih*{y:.4f},"
                f"scale=1080:{CAM_ALTURA},setsar=1[cam];"
                f"[c2]crop=ih*{prop_jogo:.4f}:ih:(iw-ih*{prop_jogo:.4f})*{fx:.3f}:0,"
                f"scale=1080:{JOGO_ALTURA},setsar=1" + (_zoom(zoom, 1080, JOGO_ALTURA) if zoom else "")
                + "[jogo];[cam][jogo]vstack[v]")
    if formato == "dividido":
        # em cima: a tela inteira da live (com fundo desfocado completando a altura);
        # embaixo: a animação, que entra como a segunda entrada do ffmpeg ([1:v])
        cima = ("[vc]split=2[d1][d2];[d1]scale=1080:960:force_original_aspect_ratio=increase,"
                "crop=1080:960,boxblur=24:2,eq=brightness=-0.1[dbg];[d2]scale=1080:-2[dfg];"
                "[dbg][dfg]overlay=(W-w)/2:(H-h)/2,setsar=1")
        return (cima + (_zoom(zoom, 1080, 960) if zoom else "") + "[cima];"
                "[1:v]scale=1080:960,setsar=1,fps=30[baixo];[cima][baixo]vstack=shortest=1[v]")
    base = _filtro_simples(formato)
    if zoom:
        return base.replace("[v]", "[vz]") + ";[vz]" + _zoom(zoom, 1080, 1920).lstrip(",") + "[v]"
    return base


def _filtro_simples(formato):
    if formato == "centro":
        return "[vc]scale=-2:1920,crop=1080:1920,setsar=1[v]"
    if formato == "barras":
        return "[vc]scale=1080:-2,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,setsar=1[v]"
    return ("[vc]split=2[b1][b2];[b1]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,boxblur=24:2,eq=brightness=-0.08[bg];[b2]scale=1080:-2[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v]")


FORMATOS = ("camera", "desfocado", "centro", "barras", "dividido")


# ---------------------------------------------------------------- câmera

def detectar_camera(arquivos, salvar_quadro):
    """Procura o rosto do streamer que aparece sempre no mesmo lugar (a câmera)
    em vários trechos da live. Devolve a caixa da câmera em frações da tela."""
    import cv2
    cascata = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    deteccoes, quadros, W, H = [], [], 0, 0
    for a, arq in enumerate(arquivos):
        cap = cv2.VideoCapture(arq)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        posicoes = np.linspace(0, max(total - 2, 0), 6).astype(int) if total > 6 else range(6)
        for q, pos in enumerate(posicoes):
            if total > 6:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(pos))
            ok, quadro = cap.read()
            if not ok:
                continue
            H, W = quadro.shape[:2]
            escala = 960 / W if W > 960 else 1.0
            cinza = cv2.cvtColor(cv2.resize(quadro, None, fx=escala, fy=escala), cv2.COLOR_BGR2GRAY)
            cinza = cv2.equalizeHist(cinza)
            idx = len(quadros)
            quadros.append(quadro)
            for (x, y, w, h) in cascata.detectMultiScale(cinza, 1.1, 5, minSize=(28, 28)):
                deteccoes.append({"amostra": a, "quadro": idx,
                                  "cx": (x + w / 2) / cinza.shape[1], "cy": (y + h / 2) / cinza.shape[0],
                                  "w": w / cinza.shape[1], "h": h / cinza.shape[0]})
        cap.release()
    if not quadros:
        raise RuntimeError("Não consegui ler o vídeo para procurar a câmera.")

    # a câmera é o rosto que aparece no MESMO lugar em vários quadros
    melhor, melhor_nota = [], 0
    for d in deteccoes:
        grupo = [e for e in deteccoes if abs(e["cx"] - d["cx"]) < 0.04 and abs(e["cy"] - d["cy"]) < 0.05]
        nota = len({e["quadro"] for e in grupo}) + len({e["amostra"] for e in grupo})
        if nota > melhor_nota:
            melhor, melhor_nota = grupo, nota
    encontrada = len({e["quadro"] for e in melhor}) >= 3

    proporcao_tela = W / H if H else 16 / 9
    if encontrada:
        fx = float(np.median([e["cx"] for e in melhor]))
        fy = float(np.median([e["cy"] for e in melhor]))
        fw = float(np.median([e["w"] for e in melhor]))
        bw = min(max(fw * 3.4, 0.12), 0.7)
        bh = bw * proporcao_tela / CAM_PROPORCAO
        x = min(max(fx - bw / 2, 0), 1 - bw)
        y = min(max(fy - bh / 2 + bh * 0.08, 0), 1 - bh)
        quadro_preview = quadros[melhor[0]["quadro"]]
    else:
        bw = 0.26
        bh = bw * proporcao_tela / CAM_PROPORCAO
        x, y = 1 - bw - 0.02, 0.03
        quadro_preview = quadros[len(quadros) // 2]
    cv2.imwrite(salvar_quadro, quadro_preview, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return {"encontrada": encontrada,
            "caixa": {"x": round(x, 4), "y": round(y, 4), "w": round(bw, 4), "h": round(bh, 4)},
            "largura": W, "altura": H}


# ---------------------------------------------------------------- gancho e pausas

def refinar_janela(pont, pico, dur_max):
    """Ajusta início e fim ao redor do pico: começa pouco antes da ação
    esquentar e termina quando ela esfria, sem passar da duração máxima."""
    n = len(pont)
    base = float(np.median(pont))
    lim = base + 0.3 * (float(pont[pico]) - base)
    # fim: quando ficar calmo por 3s seguidos
    t, calma = pico, 0
    while t < min(n - 1, pico + int(dur_max * 0.45)):
        t += 1
        calma = calma + 1 if pont[t] < lim else 0
        if calma >= 3:
            break
    fim = min(n, max(t + 1, pico + 4))
    # início: volta até achar uns segundos de calma antes da subida
    limite = max(0, fim - dur_max)
    t, calma = pico, 0
    while t > limite:
        t -= 1
        calma = calma + 1 if pont[t] < lim else 0
        if calma >= 5:
            break
    subida = t + calma
    inicio = max(limite, subida - 6)          # alguns segundos de contexto
    inicio = min(inicio, pico - 5)
    if fim - inicio < 12:                     # corte curto demais: puxa contexto
        inicio = max(limite, fim - 12)
    inicio = max(0, inicio)
    return int(inicio), int(fim)


def _rodar_ffmpeg_texto(args):
    r = subprocess.run([FFMPEG, "-hide_banner", "-nostats", *args], capture_output=True, text=True,
                       creationflags=_NO_WINDOW, encoding="utf-8", errors="replace")
    return r.stderr


def trechos_sem_pausa(arquivo, ini, fim, pausa_min=0.7, folga=0.2):
    """Devolve os trechos de [ini, fim] sem as pausas/silêncios longos."""
    dur = fim - ini
    texto = _rodar_ffmpeg_texto(["-ss", f"{ini:.2f}", "-t", f"{dur:.2f}", "-i", arquivo,
                                 "-vn", "-af", "volumedetect", "-f", "null", "-"])
    m = re.search(r"mean_volume:\s*(-?[\d.]+)", texto)
    if not m:
        return [(ini, fim)]
    ruido = min(max(float(m.group(1)) - 14, -55), -22)
    texto = _rodar_ffmpeg_texto(["-ss", f"{ini:.2f}", "-t", f"{dur:.2f}", "-i", arquivo, "-vn",
                                 "-af", f"silencedetect=noise={ruido:.1f}dB:d={pausa_min}", "-f", "null", "-"])
    inicios = [float(x) for x in re.findall(r"silence_start:\s*(-?[\d.]+)", texto)]
    fins = [float(x) for x in re.findall(r"silence_end:\s*(-?[\d.]+)", texto)]
    silencios = []
    for i, s in enumerate(inicios):
        e = fins[i] if i < len(fins) else dur
        s, e = max(0.0, s) + folga, min(dur, e) - folga
        if e - s >= 0.3:
            silencios.append((s, e))
    trechos, cursor = [], 0.0
    for s, e in silencios:
        if s - cursor >= 0.4:
            trechos.append((cursor, s))
        cursor = max(cursor, e)
    if dur - cursor >= 0.4:
        trechos.append((cursor, dur))
    mantido = sum(b - a for a, b in trechos)
    if not trechos or mantido < dur * 0.5:   # quase tudo silêncio: não mexe
        return [(ini, fim)]
    return [(ini + a, ini + b) for a, b in trechos]


def tem_audio(arquivo):
    return "Audio:" in _rodar_ffmpeg_texto(["-i", arquivo])


def _ler_progresso_ffmpeg(caminho):
    """Lê o último bloco do arquivo de -progress do ffmpeg."""
    try:
        with open(caminho, encoding="utf-8", errors="replace") as f:
            texto = f.read()
    except OSError:
        return 0.0, 0
    tempos = re.findall(r"out_time_us=(\d+)", texto)
    tamanhos = re.findall(r"total_size=(\d+)", texto)
    return (int(tempos[-1]) / 1e6 if tempos else 0.0), (int(tamanhos[-1]) if tamanhos else 0)


def baixar_trecho(chave, inicio, fim, destino, progresso, cancelado, altura_max=1080, mensagem=None):
    """Baixa só o trecho [inicio, fim] do vídeo. O yt-dlp não informa o progresso
    nesse tipo de download (ele usa o ffmpeg), então pedimos ao próprio ffmpeg
    para escrever o andamento num arquivo e acompanhamos esse arquivo."""
    if eh_youtube(chave):
        # vídeo e áudio vêm separados no YouTube; prefere H.264 (mais rápido de editar)
        formato = (f"bv*[height<={altura_max}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={altura_max}]+ba/"
                   f"b[height<={altura_max}]/b")
    else:
        formato = f"best[height<={altura_max}]/best"

    arq_prog = destino + ".progresso.txt"
    try:
        os.remove(arq_prog)
    except OSError:
        pass
    parar = threading.Event()
    duracao = max(1.0, float(fim - inicio))

    def monitorar():
        comeco = None
        while not parar.wait(0.7):
            feito_s, _tam = _ler_progresso_ffmpeg(arq_prog)
            if feito_s <= 0:
                continue
            comeco = comeco or time.time()
            frac = min(feito_s / duracao, 0.99)
            progresso(frac)
            gasto = max(0.1, time.time() - comeco)
            texto = f"{min(int(feito_s), int(duracao))} de {int(duracao)} s do trecho"
            if frac > 0.05:
                falta = gasto * (1 - frac) / frac
                texto += f" · faltam {int(falta) // 60} min" if falta >= 90 else f" · faltam {int(falta)} s"
            if mensagem:
                mensagem(texto)

    vigia = threading.Thread(target=monitorar, daemon=True)
    vigia.start()
    try:
        with _ydl(format=formato, outtmpl=destino + ".%(ext)s", merge_output_format="mkv",
                  download_ranges=download_range_func(None, [(inicio, fim)]), overwrites=True,
                  external_downloader_args={"ffmpeg_o": ["-progress", arq_prog, "-stats_period", "0.5"]}
                  ) as ydl:
            ydl.extract_info(url_da_chave(chave), download=True)
    finally:
        parar.set()
        vigia.join(timeout=2)
        try:
            os.remove(arq_prog)
        except OSError:
            pass
    if cancelado():
        raise Cancelado()
    progresso(1.0)
    return _arquivo_baixado(destino)


# cores: "vibrance" reforça as cores apagadas sem estourar as que já são fortes (pele);
# "unsharp" dá nitidez, o que ajuda principalmente na câmera ampliada
FILTROS_COR = {
    "natural": "null",
    "viva": "vibrance=intensity=0.25,eq=saturation=1.22:contrast=1.07,unsharp=5:5:0.5",
    "muito": "vibrance=intensity=0.45,eq=saturation=1.4:contrast=1.12:gamma=0.97,unsharp=5:5:0.7",
}


def renderizar_vertical(entrada, saida, segmentos, formato, camera=None, foco_jogo=0.5, extras=None):
    """Junta os segmentos (em segundos do arquivo de entrada), na ordem dada,
    e monta o vídeo vertical.

    extras (edição profissional), todos opcionais:
      realce: cor mais viva | audio: volume no padrão do TikTok
      zoom: (inicio, fim) do auge no vídeo final | flash: instante do flash
      barra: barra de progresso | ass: caminho RELATIVO a 'pasta' do arquivo .ass
      pasta: pasta de trabalho do ffmpeg (onde ficam 'fontes' e o .ass)"""
    extras = extras or {}
    n = len(segmentos)
    audio = tem_audio(entrada)
    partes = [f"[0:v]split={n}" + "".join(f"[s{i}]" for i in range(n))]
    if audio:
        partes.append(f"[0:a]asplit={n}" + "".join(f"[t{i}]" for i in range(n)))
    entradas_concat = ""
    for i, (a, b) in enumerate(segmentos):
        partes.append(f"[s{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[w{i}]")
        entradas_concat += f"[w{i}]"
        if audio:
            partes.append(f"[t{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[x{i}]")
            entradas_concat += f"[x{i}]"
    partes.append(f"{entradas_concat}concat=n={n}:v=1:a={1 if audio else 0}[vc0]" + ("[ac0]" if audio else ""))
    duracao = sum(b - a for a, b in segmentos)
    # cor
    cor = extras.get("cor") or ("viva" if extras.get("realce") else "natural")
    partes.append("[vc0]" + FILTROS_COR.get(cor, "null") + "[vc]")
    # formato vertical + zoom no auge
    zoom = None
    if extras.get("zoom"):
        from edicao import expressao_zoom
        zoom = expressao_zoom(*extras["zoom"])
    partes.append(filtro_formato(formato, camera, foco_jogo, zoom))
    atual = "v"
    def etapa(filtro_txt):
        nonlocal atual
        novo = atual + "x"
        partes.append(f"[{atual}]{filtro_txt}[{novo}]")
        atual = novo
    if extras.get("flash") is not None:
        f0 = float(extras["flash"])
        etapa(f"drawbox=x=0:y=0:w=iw:h=ih:color=white@0.6:t=fill:enable='between(t,{f0:.2f},{f0 + 0.12:.2f})'")
    if extras.get("ass"):
        etapa(f"ass=filename={extras['ass']}:fontsdir=fontes")
    if extras.get("barra"):
        partes.append(f"color=c=0xFF3B2F:s=1080x14:r=30[pb]")
        novo = atual + "b"
        partes.append(f"[{atual}][pb]overlay=x='-w+w*t/{max(duracao, 0.1):.2f}':y=H-h:shortest=1[{novo}]")
        atual = novo
    saida_a = "ac0"
    if audio and extras.get("audio"):
        partes.append("[ac0]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[ac]")
        saida_a = "ac"
    filtro = ";".join(partes)
    fundo = ["-i", extras["fundo"]] if extras.get("fundo") else []
    cmd = [FFMPEG, "-y", "-v", "error", "-i", entrada, *fundo,
           "-filter_complex", filtro, "-map", f"[{atual}]", *(["-map", f"[{saida_a}]"] if audio else []),
           "-r", "30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
           "-movflags", "+faststart", saida]
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=_NO_WINDOW,
                       cwd=extras.get("pasta") or None, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError("Falha ao gerar o vídeo: " + (r.stderr.strip()[-400:] or "erro desconhecido"))


def tempo_legivel(s):
    s = int(s)
    h, m, seg = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{seg:02d}" if h else f"{m}:{seg:02d}"
