"""Cortador de Lives: servidor local. Abra http://127.0.0.1:5005 no navegador."""
import json
import logging
import os
import shutil
import sys
import threading
import re
import time
import uuid
import webbrowser

from flask import Flask, abort, jsonify, request, send_from_directory

import cortador as c
import hashtags as ht
import atualizador
import edicao as ed
import animacoes as anim

PORTA = 5005
AQUI = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=None)
trabalhos = {}
trava = threading.Lock()
CHAVE_OK = re.compile(r"^(?:\d{4,20}|yt-[A-Za-z0-9_-]{11})$")


def novo_trabalho(**extra):
    tid = uuid.uuid4().hex[:10]
    t = {"id": tid, "etapa": "", "progresso": 0.0, "mensagem": "", "erro": None,
         "pronto": False, "cancelar": False, "criado": time.time(), **extra}
    with trava:
        trabalhos[tid] = t
    return t


def atualizar(t, etapa=None, progresso=None, mensagem=None):
    if etapa is not None:
        t["etapa"] = etapa
    if progresso is not None:
        t["progresso"] = round(float(progresso), 3)
    if mensagem is not None:
        t["mensagem"] = mensagem


def publico(t):
    saida = {k: v for k, v in t.items() if k not in ("cancelar", "pontuacao") and not k.startswith("_")}
    if "clipes" in saida:
        saida["clipes"] = [{k: v for k, v in cl.items() if not k.startswith("_")} for cl in saida["clipes"]]
    return saida


# ---------------------------------------------------------------- configuração (chave da IA)

ARQ_CONFIG = os.path.join(AQUI, "config.json")


def ler_config():
    try:
        with open(ARQ_CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def chave_ia():
    return (ler_config().get("chave_api") or os.environ.get("ANTHROPIC_API_KEY") or "").strip()


# ---------------------------------------------------------------- análise

def rodar_analise(t, url, duracao_corte, quantidade, usar_chat):
    cancelado = lambda: t["cancelar"]
    try:
        atualizar(t, "link", 0, "Lendo o link…")
        vid = c.resolver_link(url, lambda m: atualizar(t, mensagem=m))
        info = c.info_video(vid)
        t["video"] = info
        pasta = os.path.join(c.PASTA_BASE, vid)
        trabalho_dir = os.path.join(pasta, "_temp")
        os.makedirs(trabalho_dir, exist_ok=True)

        tempos_chat = None
        if usar_chat:
            atualizar(t, "chat", 0, "Lendo o chat do vídeo…")
            try:
                mensagens = c.baixar_chat(vid, info["duracao"],
                                          lambda p: atualizar(t, progresso=p), cancelado,
                                          pasta=trabalho_dir)
                if mensagens:
                    t["_chat"] = mensagens
                    tempos_chat = [m[0] for m in mensagens]
            except c.Cancelado:
                raise
            except Exception:
                tempos_chat = None
            t["chat_usado"] = bool(tempos_chat)
            t["mensagens_chat"] = len(tempos_chat or [])

        atualizar(t, "audio", 0, "Baixando o áudio da live…")
        arquivo = None
        for tentativa in range(1, 5):
            try:
                arquivo = c.baixar_audio(
                    vid, trabalho_dir, lambda p: atualizar(t, progresso=p), cancelado,
                    mensagem=lambda m: atualizar(t, mensagem="Baixando o áudio da live: " + m))
                break
            except c.Cancelado:
                raise
            except Exception as e:
                if tentativa == 4 or not erro_de_conexao(e):
                    raise
                atualizar(t, mensagem=f"A conexão caiu. Tentando de novo ({tentativa + 1} de 4), "
                                      "continuando de onde parou…")
                time.sleep(10 * tentativa)

        atualizar(t, "volume", 0, "Medindo os momentos mais animados…")
        volume = c.volume_por_segundo(arquivo, info["duracao"],
                                      lambda p: atualizar(t, progresso=p), cancelado)
        try:
            os.remove(arquivo)
        except OSError:
            pass

        n = max(len(volume), int(info["duracao"] or 0))
        if n < duracao_corte + 40:
            raise ValueError("O vídeo é curto demais para gerar cortes desse tamanho.")
        pont = c.pontuar(volume, tempos_chat, n)
        momentos = c.escolher_momentos(pont, duracao_corte, quantidade)
        for i, m in enumerate(momentos):
            m["id"] = i + 1
            m["rotulo"] = c.tempo_legivel(m["pico"])
        t.update(momentos=momentos, serie=c.resumir_serie(pont), duracao_total=n,
                 duracao_corte=duracao_corte)
        atualizar(t, "analisado", 1, f"{len(momentos)} momentos encontrados.")
        t["pronto"] = True
    except c.Cancelado:
        atualizar(t, "cancelado", mensagem="Cancelado.")
        t["pronto"] = True
    except Exception as e:
        t["erro"] = traduzir_erro(e, nome_plataforma(t))
        t["pronto"] = True


# ---------------------------------------------------------------- cortes

def rodar_cortes(t, vid, momentos, opcoes):
    """Gera os cortes em 4 fases: baixar -> transcrever -> textos -> editar.
    Os textos (título, legenda, hashtags) ficam prontos antes da edição, porque o
    título e a legenda animada vão gravados no vídeo."""
    cancelado = lambda: t["cancelar"]
    pasta = os.path.join(c.PASTA_BASE, vid)
    temp = os.path.join(pasta, "_temp")
    brutos = os.path.join(pasta, "_brutos")   # guardados para refazer um corte com outro título
    shutil.rmtree(brutos, ignore_errors=True)
    os.makedirs(temp, exist_ok=True)
    os.makedirs(brutos, exist_ok=True)
    t["clipes"] = []
    edc = opcoes["edicao"]
    folga = 3
    total = len(momentos)
    # quanto da barra cada fase ocupa
    P_BAIXAR, P_VOZ, P_TEXTO = (0.45, 0.20, 0.05) if edc["legenda"] else (0.55, 0.0, 0.05)
    P_EDITAR = 1 - P_BAIXAR - P_VOZ - P_TEXTO
    try:
        # ---------- 1. baixar os trechos
        itens = []
        for i, m in enumerate(momentos):
            ini, fim, pico = int(m["inicio"]), int(m["fim"]), m.get("pico")
            base = f"corte_{i + 1:02d}_{c.tempo_legivel(ini).replace(':', '-')}"
            atualizar(t, "baixando", P_BAIXAR * i / total, f"Corte {i + 1} de {total}: baixando o trecho…")
            comeco = max(0, ini - folga)
            bruto = c.baixar_trecho(
                vid, comeco, fim + folga, os.path.join(brutos, base),
                lambda p, i=i: atualizar(t, progresso=P_BAIXAR * (i + p) / total), cancelado,
                mensagem=lambda msg, i=i: atualizar(t, mensagem=f"Corte {i + 1} de {total}: baixando · {msg}"))
            a, b = ini - comeco, fim - comeco
            segmentos = c.trechos_sem_pausa(bruto, a, b) if opcoes["silencios"] else [(a, b)]
            gancho = None
            if opcoes["gancho"] and pico is not None and int(pico) - ini >= 5:
                h0 = int(pico) - comeco - 0.5
                gancho = (h0, min(h0 + 2.5, b))
                segmentos = [gancho] + segmentos
            ref = pico if pico is not None else (ini + fim) // 2
            msgs = ht.mensagens_do_momento(opcoes.get("_chat"), ref)
            itens.append({"i": i, "base": base, "bruto": bruto, "ini": ini, "fim": fim, "a": a, "b": b,
                          "pico_bruto": (int(pico) - comeco) if pico is not None else None,
                          "segmentos": segmentos, "gancho": gancho, "msgs": msgs, "palavras": []})
            if cancelado():
                raise c.Cancelado()

        # ---------- 2. transcrever a fala (legenda animada)
        if edc["legenda"]:
            try:
                if not ed.voz_instalada():
                    raise RuntimeError("o reconhecimento de voz não está instalado; feche e abra o iniciar.bat")
                if not ed.modelo_baixado():
                    atualizar(t, "legenda", P_BAIXAR, "Baixando o reconhecimento de voz (só na primeira vez, ~145 MB)…")
                ed.carregar_modelo(
                    progresso=lambda p: atualizar(t, progresso=P_BAIXAR + P_VOZ * 0.5 * p),
                    mensagem=lambda msg: atualizar(t, mensagem="Baixando o reconhecimento de voz (só na primeira vez) · " + msg))
                for it in itens:
                    k = it["i"]
                    atualizar(t, "legenda", P_BAIXAR + P_VOZ * (0.5 + 0.5 * k / total),
                              f"Corte {k + 1} de {total}: transcrevendo a fala…")
                    it["palavras"] = ed.transcrever(it["bruto"], it["a"], it["b"])
                    if cancelado():
                        raise c.Cancelado()
            except c.Cancelado:
                raise
            except Exception as e:
                edc["legenda"] = False
                t["aviso_edicao"] = f"Não consegui fazer a legenda animada ({str(e)[:160]}). Os cortes saíram sem ela."

        # ---------- 3. textos: diagnóstico, título, legenda da publicação, hashtags
        atualizar(t, "textos", P_BAIXAR + P_VOZ, "Escrevendo títulos, legendas e hashtags…")
        clipes = []
        for it in itens:
            k = it["i"]
            diag = ht.diagnosticar(it["msgs"], 0)
            clipes.append({
                "id": k + 1, "arquivo": it["base"] + ".mp4", "inicio": it["ini"], "fim": it["fim"],
                "rotulo": c.tempo_legivel(it["ini"]), "gancho": bool(it["gancho"]),
                "duracao": round(sum(y - x for x, y in it["segmentos"]), 1),
                "diagnostico": diag, "hashtags": ht.hashtags_basicas(opcoes["video"], diag),
                "legendas": ht.legendas_basicas(opcoes["video"], diag, k + 1),
                "titulo": ht.titulo_basico(diag, k + 1) if edc["titulo"] else "",
                "fonte_hashtags": "basica", "_mensagens": it["msgs"][:60], "_base": it["base"],
                "_fala": ed.texto_falado(it["palavras"])})
        if opcoes.get("ia"):
            rodar_ia(t, opcoes["video"], clipes, titulo=edc["titulo"])

        # ---------- 4. editar
        for it, cl in zip(itens, clipes):
            k = it["i"]
            atualizar(t, "editando", P_BAIXAR + P_VOZ + P_TEXTO + P_EDITAR * k / total,
                      f"Corte {k + 1} de {total}: editando…")
            cl["_spec"] = montar_spec(it, opcoes, edc)
            renderizar_corte(pasta, cl)
            cl["url"] = f"/cortes/{vid}/{cl['arquivo']}?v={int(time.time())}"
            salvar_legenda(pasta, cl)
            t["clipes"].append(cl)
            if cancelado():
                raise c.Cancelado()
        shutil.rmtree(temp, ignore_errors=True)
        atualizar(t, "concluido", 1, f"{total} cortes prontos.")
        t["pasta"] = pasta
    except c.Cancelado:
        atualizar(t, "cancelado", mensagem="Cancelado. Os cortes já prontos foram mantidos.")
    except Exception as e:
        t["erro"] = traduzir_erro(e, nome_plataforma(t))
    t["pronto"] = True


def montar_spec(it, opcoes, edc):
    """Tudo o que é preciso para (re)fazer a edição de um corte."""
    segs = it["segmentos"]
    zoom = None
    if edc["zoom"] and it["pico_bruto"] is not None:
        tz = ed.tempo_no_final(it["pico_bruto"], segs)
        if tz is not None:
            zoom = (max(0.0, tz - 0.2), tz + 1.4)
    return {"bruto": it["bruto"], "segmentos": segs, "formato": opcoes["formato"],
            "camera": opcoes.get("camera"), "foco": opcoes.get("foco_jogo", 0.5),
            "palavras": ed.mapear(it["palavras"], segs) if edc["legenda"] else [],
            "legenda": edc["legenda"], "marca": edc["marca"], "zoom": zoom,
            "flash": (it["gancho"][1] - it["gancho"][0]) if (edc["flash"] and it["gancho"]) else None,
            "barra": edc["barra"], "cor": edc["cor"], "audio": edc["audio"],
            "estilo_titulo": edc["estilo_titulo"], "animacao": opcoes.get("animacao", "aleatoria"),
            "semente": f"{it['bruto']}|{it['i']}"}


def renderizar_corte(pasta, cl):
    sp = cl["_spec"]
    duracao = sum(y - x for x, y in sp["segmentos"])
    rel_ass = None
    if sp["legenda"] or cl.get("titulo") or sp["marca"]:
        caminho_ass = os.path.join(pasta, "_brutos", cl["_base"] + ".ass")
        ed.montar_ass(caminho_ass, sp["palavras"], duracao, sp["formato"], titulo=cl.get("titulo") or "",
                      marca=sp["marca"], legenda=sp["legenda"], estilo_titulo=sp.get("estilo_titulo", "contorno"))
        rel_ass = os.path.relpath(caminho_ass, AQUI).replace("\\", "/")
    fundo = None
    if sp["formato"] == "dividido":
        # a animação é gerada uma vez por corte e reaproveitada se o corte for refeito
        fundo = os.path.join(pasta, "_brutos", cl["_base"] + "_animacao.mp4")
        if not os.path.isfile(fundo) or sp.get("_dur_animacao", 0) < duracao:
            cl["animacao"] = anim.TIPOS.get(anim.gerar(fundo, duracao, sp["animacao"], sp["semente"]), "")
            sp["_dur_animacao"] = duracao
    extras = {"fundo": fundo, "cor": sp.get("cor", "viva"), "audio": sp.get("audio", True), "zoom": sp["zoom"], "flash": sp["flash"],
              "barra": sp["barra"], "ass": rel_ass, "pasta": AQUI}
    c.renderizar_vertical(sp["bruto"], os.path.join(pasta, cl["arquivo"]), sp["segmentos"], sp["formato"],
                          sp["camera"], sp["foco"], extras=extras)


def salvar_legenda(pasta, clipe):
    """Arquivo .txt ao lado do vídeo, pronto para copiar na postagem."""
    linhas = [f"Corte {clipe['id']} ({clipe['rotulo']})",
              f"Tipo: {clipe['diagnostico'].get('nome', '')}",
              f"Diagnóstico: {clipe['diagnostico'].get('texto', '')}",
              f"Título no vídeo: {clipe.get('titulo') or '(sem título)'}", "",
              "HASHTAGS", " ".join(clipe["hashtags"]), ""]
    for k, leg in enumerate(clipe.get("legendas") or [], 1):
        linhas += [f"LEGENDA - OPÇÃO {k}", leg, " ".join(clipe["hashtags"]), ""]
    try:
        with open(os.path.join(pasta, clipe["_base"] + ".txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(linhas) + "\n")
    except OSError:
        pass


def rodar_ia(t, video, clipes, titulo=True):
    chave = chave_ia()
    if not chave:
        t["aviso_ia"] = "A IA não está configurada. Usei os textos básicos."
        return
    try:
        atualizar(t, "textos", None, "Pesquisando hashtags em alta no TikTok…")
        tendencias = ht.pesquisar_tendencias(chave, video)
        atualizar(t, "textos", None, "A IA está escrevendo títulos, legendas e hashtags…")
        entrada = [{"id": cl["id"], "diag": cl["diagnostico"], "mensagens": cl["_mensagens"],
                    "duracao": cl["duracao"], "fala": cl.get("_fala", "")} for cl in clipes]
        resultado = ht.hashtags_com_ia(chave, video, entrada, tendencias)
        for cl in clipes:
            r = resultado.get(cl["id"])
            if not r:
                continue
            if r.get("legendas"):
                cl["legendas"] = r["legendas"]
            if titulo and r.get("titulo"):
                cl["titulo"] = r["titulo"]
            if r["hashtags"]:
                cl["hashtags"] = r["hashtags"]
                cl["diagnostico"] = {**cl["diagnostico"], "texto": r["diagnostico"] or cl["diagnostico"]["texto"]}
                cl["fonte_hashtags"] = "ia"
        t["tendencias"] = tendencias
    except Exception as e:
        t["aviso_ia"] = ("A IA não respondeu (" + traduzir_erro_ia(e) + "). "
                         "Usei os textos básicos.")


def traduzir_erro_ia(e):
    nome = type(e).__name__
    if nome == "AuthenticationError":
        return "chave inválida"
    if nome == "PermissionDeniedError":
        return "a chave não tem permissão"
    if nome == "RateLimitError":
        return "limite de uso atingido, tente mais tarde"
    if nome == "APIConnectionError":
        return "sem conexão"
    if "credit" in str(e).lower() or "billing" in str(e).lower():
        return "sem créditos na conta da API"
    return str(e)[:120] or nome


def procurar_camera(origem, t):
    """Baixa 3 trechos curtos (720p) e procura o rosto do streamer."""
    vid = origem["video"]["id"]
    pasta = os.path.join(c.PASTA_BASE, vid)
    temp = os.path.join(pasta, "_temp")
    os.makedirs(temp, exist_ok=True)
    melhores = sorted(origem.get("momentos") or [], key=lambda m: -m["forca"])[:3]
    tempos = [m["pico"] for m in melhores] or [int(origem.get("duracao_total", 60) / 2)]
    n = len(tempos)
    arquivos = []
    for k, tp in enumerate(tempos):
        atualizar(t, "baixando", k / n, f"Baixando o trecho {k + 1} de {n}…")
        # para achar o rosto, 720p basta e baixa bem mais rápido
        arquivos.append(c.baixar_trecho(
            vid, max(0, tp - 1), tp + 2, os.path.join(temp, f"cam_{k}"),
            lambda p, k=k: atualizar(t, progresso=(k + p) / n * 0.95), lambda: t["cancelar"],
            altura_max=720,
            mensagem=lambda m, k=k: atualizar(t, mensagem=f"Baixando o trecho {k + 1} de {n} · {m}")))
    atualizar(t, "rosto", 0.96, "Procurando o rosto do streamer…")
    imagem = os.path.join(pasta, "camera.jpg")
    res = c.detectar_camera(arquivos, imagem)
    for a in arquivos:
        try:
            os.remove(a)
        except OSError:
            pass
    res["imagem"] = f"/cortes/{vid}/camera.jpg?v={int(time.time())}"
    return res


def rodar_camera(t, origem):
    try:
        origem["camera"] = procurar_camera(origem, t)
        t["resultado"] = origem["camera"]
        atualizar(t, "pronto", 1, "Câmera encontrada.")
    except c.Cancelado:
        t["erro"] = "Cancelado."
    except Exception as e:
        t["erro"] = traduzir_erro(e, nome_plataforma(origem))
    t["pronto"] = True


def nome_plataforma(t):
    v = t.get("video") or {}
    if v.get("plataforma") == "YouTube" or str(v.get("id", "")).startswith("yt-"):
        return "o YouTube"
    if v.get("plataforma") == "Twitch" or v.get("id"):
        return "a Twitch"
    return ""


def erro_de_conexao(e):
    baixo = str(e).lower()
    return any(x in baixo for x in ("timed out", "timeout", "urlopen error", "getaddrinfo",
                                     "connection reset", "connection aborted", "remote end closed",
                                     "incompleteread", "unable to download", "10054", "10060"))


def traduzir_erro(e, plataforma=""):
    # tira os códigos de cor do terminal (ex.: "[0;31mERROR:[0m") das mensagens
    txt = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")
    baixo = txt.lower()
    if "subscriber" in baixo or "sub-only" in baixo or "subscribers-only" in baixo:
        return "Este vídeo é exclusivo para inscritos do canal e não pode ser baixado."
    if "members-only" in baixo or "members only" in baixo or "join this channel" in baixo:
        return "Este vídeo do YouTube é exclusivo para membros do canal e não pode ser baixado."
    if "private video" in baixo:
        return "Este vídeo do YouTube é privado."
    if "sign in to confirm" in baixo and "bot" in baixo:
        return ("O YouTube bloqueou o download temporariamente (ele achou que era um robô). "
                "Espere alguns minutos e tente de novo.")
    if "sign in to confirm your age" in baixo or "age-restricted" in baixo:
        return "Este vídeo do YouTube tem restrição de idade e não pode ser baixado sem login."
    if "video unavailable" in baixo:
        return "Este vídeo do YouTube não está disponível (foi apagado ou bloqueado)."
    if "requested format is not available" in baixo or "n challenge" in baixo or "js runtime" in baixo:
        return ("Não consegui baixar este vídeo. Feche o programa e abra o iniciar.bat de novo "
                "para atualizar o baixador.")
    if "does not exist" in baixo or "404" in baixo or "not found" in baixo:
        return "Vídeo não encontrado. Ele pode ter sido apagado ou o link está errado."
    if "urlopen error" in baixo or "getaddrinfo" in baixo or "timed out" in baixo:
        onde = plataforma or "o site do vídeo"
        return (f"A conexão com {onde} caiu várias vezes. Sua internet pode estar lenta ou instável. "
                "Clique em Encontrar momentos de novo: o download continua de onde parou.")
    return txt[:500] or "Erro desconhecido."


# ---------------------------------------------------------------- rotas

@app.get("/")
def inicio():
    return send_from_directory(AQUI, "interface.html")


@app.post("/api/analisar")
def analisar():
    d = request.get_json(force=True) or {}
    url = str(d.get("url") or "").strip()
    if not url:
        return jsonify(erro="Cole o link de uma live ou vídeo da Twitch."), 400
    dur = int(d.get("duracao") or 45)
    dur = min(max(dur, 10), 180)
    qtd = min(max(int(d.get("quantidade") or 8), 1), 30)
    t = novo_trabalho(tipo="analise")
    threading.Thread(target=rodar_analise, args=(t, url, dur, qtd, bool(d.get("chat", True))),
                     daemon=True).start()
    return jsonify(id=t["id"])


def ler_opcoes_edicao(e):
    sim = lambda k: bool(e.get(k, True))
    marca = re.sub(r"[^\w@.\- ]", "", str(e.get("marca") or ""))[:30].strip()
    cor = e.get("cor") if e.get("cor") in c.FILTROS_COR else ("viva" if e.get("realce", True) else "natural")
    estilo = e.get("estilo_titulo") if e.get("estilo_titulo") in ed.ESTILOS_TITULO else "contorno"
    return {"legenda": sim("legenda"), "titulo": sim("titulo"), "zoom": sim("zoom"), "flash": sim("flash"),
            "barra": sim("barra"), "audio": bool(e.get("audio", e.get("realce", True))), "cor": cor,
            "estilo_titulo": estilo, "marca": marca}


@app.post("/api/cortar")
def cortar():
    d = request.get_json(force=True) or {}
    origem = trabalhos.get(str(d.get("analise")))
    if not origem or not origem.get("video"):
        return jsonify(erro="Análise não encontrada. Analise o vídeo de novo."), 400
    total = origem.get("duracao_total", 0)
    momentos = []
    for m in d.get("momentos") or []:
        ini, fim = int(m.get("inicio", 0)), int(m.get("fim", 0))
        ini, fim = max(0, ini), min(total, fim)
        if fim - ini >= 3:
            pico = m.get("pico")
            pico = int(pico) if isinstance(pico, (int, float)) and ini <= pico <= fim else None
            momentos.append({"inicio": ini, "fim": fim, "pico": pico})
    if not momentos:
        return jsonify(erro="Escolha pelo menos um momento."), 400
    formato = d.get("formato") if d.get("formato") in c.FORMATOS else "desfocado"
    camera = None
    if formato == "camera":
        cx = d.get("camera") or {}
        try:
            camera = {k: min(max(float(cx[k]), 0.0), 1.0) for k in ("x", "y", "w", "h")}
        except (KeyError, TypeError, ValueError):
            return jsonify(erro="Marque onde fica a câmera do streamer."), 400
        if camera["w"] < 0.03 or camera["h"] < 0.03:
            return jsonify(erro="A área da câmera está pequena demais."), 400
    try:
        foco = min(max(float(d.get("foco_jogo", 0.5)), 0.0), 1.0)
    except (TypeError, ValueError):
        foco = 0.5
    opcoes = {"formato": formato, "camera": camera, "foco_jogo": foco,
              "gancho": bool(d.get("gancho", True)), "silencios": bool(d.get("silencios", True)),
              "ia": bool(d.get("ia")) and bool(chave_ia()),
              "edicao": ler_opcoes_edicao(d.get("edicao") or {}),
              "video": origem["video"], "_chat": origem.get("_chat"),
              "animacao": d.get("animacao") if d.get("animacao") in anim.GERADORES else "aleatoria"}
    t = novo_trabalho(tipo="cortes", video=origem["video"])
    threading.Thread(target=rodar_cortes, args=(t, origem["video"]["id"], momentos, opcoes),
                     daemon=True).start()
    return jsonify(id=t["id"])


@app.post("/api/camera")
def camera():
    d = request.get_json(force=True) or {}
    origem = trabalhos.get(str(d.get("analise")))
    if not origem or not origem.get("video"):
        return jsonify(erro="Análise não encontrada. Analise o vídeo de novo."), 400
    if origem.get("camera") and not d.get("de_novo"):
        return jsonify(pronto=True, resultado=origem["camera"])
    t = novo_trabalho(tipo="camera", video=origem["video"])
    threading.Thread(target=rodar_camera, args=(t, origem), daemon=True).start()
    return jsonify(id=t["id"])


@app.get("/api/config")
def ver_config():
    chave = chave_ia()
    return jsonify(ia=bool(chave), final=chave[-4:] if chave else "")


@app.post("/api/config")
def salvar_config():
    d = request.get_json(force=True) or {}
    chave = str(d.get("chave") or "").strip()
    cfg = ler_config()
    if not chave:
        cfg.pop("chave_api", None)
    else:
        if not chave.startswith("sk-ant-"):
            return jsonify(erro="Essa não parece uma chave da API do Claude (ela começa com sk-ant-)."), 400
        try:
            ht.testar_chave(chave)
        except Exception as e:
            return jsonify(erro="A chave não funcionou: " + traduzir_erro_ia(e) + "."), 400
        cfg["chave_api"] = chave
    with open(ARQ_CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    return ver_config()


# ---------------------------------------------------------------- atualização

def trabalhando():
    return any(not t.get("pronto") for t in trabalhos.values())


def reiniciar_em_breve():
    """Sai com código 3: o iniciar.bat reabre o programa já atualizado."""
    threading.Timer(1.5, lambda: os._exit(3)).start()


@app.get("/api/versao")
def ver_versao():
    local = atualizador.versao_local()
    resp = {"atual": local.get("versao"), "disponivel": False, "voltar": atualizador.tem_backup()}
    try:
        resp.update(atualizador.verificar())
    except Exception:
        resp["offline"] = True
    return jsonify(resp)


@app.post("/api/atualizar")
def rota_atualizar():
    if trabalhando():
        return jsonify(erro="Espere terminar a análise ou os cortes antes de atualizar."), 409
    try:
        versao = atualizador.atualizar()
    except Exception as e:
        return jsonify(erro="Não consegui atualizar: " + str(e)[:200]), 500
    reiniciar_em_breve()
    return jsonify(ok=True, versao=versao)


@app.post("/api/voltar-versao")
def rota_voltar_versao():
    if trabalhando():
        return jsonify(erro="Espere terminar a análise ou os cortes antes."), 409
    try:
        versao = atualizador.voltar_versao()
    except Exception as e:
        return jsonify(erro=str(e)[:200]), 500
    reiniciar_em_breve()
    return jsonify(ok=True, versao=versao)


def rodar_refazer(t, origem, cl, titulo):
    try:
        pasta = os.path.join(c.PASTA_BASE, origem["video"]["id"])
        if not os.path.isfile(cl["_spec"]["bruto"]):
            raise RuntimeError("O trecho original deste corte não está mais guardado. Gere os cortes de novo.")
        atualizar(t, "editando", 0.3, "Refazendo o corte com o novo título…")
        cl["titulo"] = titulo
        renderizar_corte(pasta, cl)
        cl["url"] = f"/cortes/{origem['video']['id']}/{cl['arquivo']}?v={int(time.time())}"
        salvar_legenda(pasta, cl)
        t["resultado"] = {k: v for k, v in cl.items() if not k.startswith("_")}
        atualizar(t, "pronto", 1, "Corte refeito.")
    except Exception as e:
        t["erro"] = traduzir_erro(e)
    t["pronto"] = True


@app.post("/api/refazer")
def refazer():
    d = request.get_json(force=True) or {}
    origem = trabalhos.get(str(d.get("trabalho")))
    cl = next((x for x in (origem or {}).get("clipes", []) if x.get("id") == d.get("id")), None)
    if not origem or not cl or "_spec" not in cl:
        return jsonify(erro="Corte não encontrado. Gere os cortes de novo."), 400
    if any(not x.get("pronto") and x.get("tipo") == "refazer" for x in trabalhos.values()):
        return jsonify(erro="Espere terminar o corte que está sendo refeito."), 409
    titulo = re.sub(r"\s+", " ", str(d.get("titulo") or "")).strip()[:60]
    t = novo_trabalho(tipo="refazer", video=origem["video"])
    threading.Thread(target=rodar_refazer, args=(t, origem, cl, titulo), daemon=True).start()
    return jsonify(id=t["id"])


@app.get("/api/trabalho/<tid>")
def ver_trabalho(tid):
    t = trabalhos.get(tid)
    if not t:
        abort(404)
    return jsonify(publico(t))


@app.post("/api/trabalho/<tid>/cancelar")
def cancelar(tid):
    t = trabalhos.get(tid)
    if t:
        t["cancelar"] = True
    return jsonify(ok=True)


@app.post("/api/abrir-pasta/<vid>")
def abrir_pasta(vid):
    if not CHAVE_OK.match(vid):
        abort(400)
    pasta = os.path.join(c.PASTA_BASE, vid)
    if not os.path.isdir(pasta):
        abort(404)
    if sys.platform == "win32":
        os.startfile(pasta)
    return jsonify(ok=True, pasta=pasta)


@app.get("/cortes/<vid>/<nome>")
def servir_corte(vid, nome):
    if not CHAVE_OK.match(vid):
        abort(400)
    return send_from_directory(os.path.join(c.PASTA_BASE, vid), nome)


if __name__ == "__main__":
    os.makedirs(c.PASTA_BASE, exist_ok=True)
    if "--sem-navegador" not in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{PORTA}")).start()
    print(f"\n  Cortador de Lives rodando em http://127.0.0.1:{PORTA}")
    print("  Para fechar, feche esta janela.\n")
    # esconde o aviso de "development server" e o log de cada requisição
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    app.run(host="127.0.0.1", port=PORTA, debug=False, threaded=True)
