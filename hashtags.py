"""Diagnóstico de cada corte e sugestão de hashtags.

Dois modos:
- Sem IA (grátis): usa o que o chat escreveu no momento, o jogo e o canal.
- Com IA (opcional): pesquisa na web as hashtags em alta no TikTok e pede
  ao Claude para escolher as melhores para cada corte. Precisa de uma chave
  da API do Claude (console.anthropic.com), que é paga por uso.
"""
import json
import re
import unicodedata
from collections import Counter

# ---------------------------------------------------------------- tipos de momento

TIPOS = {
    "engracado": {
        "nome": "Engraçado",
        "frase": "O chat caiu na risada",
        "palavras": ["kkk", "kkkk", "haha", "hahaha", "rsrs", "kekw", "lul", "lulw", "omegalul",
                     "icant", "morri", "chorando", "to chorando", "mds kkk", "pqp kkk",
                     ":face-with-tears-of-joy:", ":rolling-on-the-floor-laughing:", "😂", "🤣", "💀"],
        "hashtags": ["#humor", "#engraçado", "#memes"],
    },
    "hype": {
        "nome": "Susto / reação",
        "frase": "O chat ficou chocado",
        "palavras": ["pog", "pogchamp", "poggers", "omg", "wtf", "caralho", "nossa", "meu deus",
                     "que isso", "mds", "socorro", "assustou", "susto", "monkas", "😱", "😮", "😳",
                     ":face-screaming-in-fear:", ":astonished-face:"],
        "hashtags": ["#reação", "#susto"],
    },
    "jogada": {
        "nome": "Jogada absurda",
        "frase": "O chat elogiou a jogada",
        "palavras": ["gg", "ez", "clutch", "jogou muito", "brabo", "braba", "monstro", "absurdo",
                     "insano", "amassou", "deus", "goat", "aimbot", "hack", "🔥", "🐐", ":fire:"],
        "hashtags": ["#jogadas", "#clutch", "#gameplay"],
    },
    "fail": {
        "nome": "Fail / raiva",
        "frase": "O chat zoou o erro",
        "palavras": ["noob", "rip", "f", "fff", "bagre", "vacilou", "tiltou", "tilt", "rage",
                     "perdeu", "errou", "chorou", "pistola", "ragequit", "😭", ":loudly-crying-face:"],
        "hashtags": ["#fail", "#rage"],
    },
    "polemica": {
        "nome": "Polêmica",
        "frase": "O chat entrou em debate",
        "palavras": ["polemica", "polêmica", "cancelado", "treta", "que papo", "????", "oxi",
                     "falou mesmo", "ratio", "mentira", "verdade"],
        "hashtags": ["#polêmica", "#opinião"],
    },
}

# jogos populares: palavra no título/tags -> hashtags
JOGOS = [
    (["minecraft"], ["#minecraft"]),
    (["gta", "grand theft auto"], ["#gta", "#gtarp"]),
    (["valorant"], ["#valorant"]),
    (["league of legends", "lol "], ["#leagueoflegends", "#lol"]),
    (["fortnite"], ["#fortnite"]),
    (["free fire", "freefire"], ["#freefire"]),
    (["counter-strike", "cs2", "csgo", "cs:go"], ["#cs2", "#counterstrike"]),
    (["ea sports fc", "fifa", "fc 2"], ["#eafc", "#futebol"]),
    (["call of duty", "warzone"], ["#warzone", "#callofduty"]),
    (["roblox"], ["#roblox"]),
    (["fall guys"], ["#fallguys"]),
    (["among us"], ["#amongus"]),
    (["dota"], ["#dota2"]),
    (["rocket league"], ["#rocketleague"]),
    (["apex"], ["#apexlegends"]),
    (["pubg"], ["#pubg"]),
    (["rainbow six", "r6"], ["#rainbowsix"]),
    (["clash royale"], ["#clashroyale"]),
    (["brawl stars"], ["#brawlstars"]),
    (["genshin"], ["#genshinimpact"]),
    (["terror", "horror", "phasmophobia"], ["#terror", "#jogodeterror"]),
    (["just chatting", "conversando", "react", "reagindo"], ["#react"]),
]

STOPWORDS = set("""a o e de da do que um uma pra para no na os as é eu ele ela isso esse essa
mas com se não nao ta tá vc voce você me te ai aí la lá ja já so só mano kk k""".split())


def _sem_acento(s):
    return "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")


def _tag(texto):
    """Transforma um nome (canal, jogo) em hashtag válida."""
    limpo = re.sub(r"[^0-9a-z]", "", _sem_acento(str(texto)).lower())
    return "#" + limpo if len(limpo) >= 2 else ""


def _contem(texto, palavra):
    if len(palavra) <= 3 and palavra.isalpha():
        return re.search(r"(?<![a-z])" + re.escape(palavra) + r"(?![a-z])", texto) is not None
    return palavra in texto


def mensagens_do_momento(chat, pico, antes=8, depois=20):
    if not chat:
        return []
    return [txt for (t, txt) in chat if pico - antes <= t <= pico + depois and txt]


def diagnosticar(mensagens, forca):
    """Classifica o momento pelo que o chat escreveu."""
    contagem = Counter()
    for m in mensagens:
        baixo = m.lower()
        for chave, tipo in TIPOS.items():
            if any(_contem(baixo, p) for p in tipo["palavras"]):
                contagem[chave] += 1
    palavras = Counter()
    for m in mensagens:
        for w in re.findall(r"[\wÀ-ÿ:'-]{2,}", m.lower()):
            if w not in STOPWORDS and not w.isdigit():
                palavras[w] += 1
    destaque = [w for w, _ in palavras.most_common(5)]
    if contagem:
        principal, votos = contagem.most_common(1)[0]
        tipo = TIPOS[principal]
        segundo = [TIPOS[k]["nome"] for k, v in contagem.most_common(2)[1:] if v >= votos * 0.5]
        texto = f"{tipo['frase']} ({votos} de {len(mensagens)} mensagens)."
        if segundo:
            texto += f" Também teve {segundo[0].lower()}."
        return {"tipo": principal, "nome": tipo["nome"], "texto": texto, "palavras_chat": destaque,
                "mensagens": len(mensagens)}
    if mensagens:
        return {"tipo": "", "nome": "Momento animado", "texto":
                f"O chat ficou agitado ({len(mensagens)} mensagens), sem um tom claro.",
                "palavras_chat": destaque, "mensagens": len(mensagens)}
    return {"tipo": "", "nome": "Pico de volume", "texto":
            "Detectado pelo volume do áudio (grito, risada ou empolgação). Sem chat para confirmar.",
            "palavras_chat": [], "mensagens": 0}


def jogo_do_video(video):
    texto = " ".join([video.get("jogo") or "", video.get("titulo") or "",
                      " ".join(video.get("tags") or [])]).lower() + " "
    for chaves, tags in JOGOS:
        if any(k in texto for k in chaves):
            return tags
    if video.get("jogo"):
        t = _tag(video["jogo"])
        return [t] if t else []
    return []


def hashtags_basicas(video, diag):
    """Sugestão sem IA: tipo do momento + jogo + streamer + alcance."""
    tags = []
    if diag.get("tipo"):
        tags += TIPOS[diag["tipo"]]["hashtags"][:2]
    tags += jogo_do_video(video)[:2]
    canal = _tag(video.get("canal") or "")
    if canal:
        tags.append(canal)
    tags += ["#cortes", "#twitchbr" if video.get("plataforma") == "Twitch" else "#lives", "#fyp"]
    vistos, final = set(), []
    for t in tags:
        if t and t.lower() not in vistos:
            vistos.add(t.lower())
            final.append(t)
    return final[:7]


# ---------------------------------------------------------------- legenda da publicação

# Frases de gancho por tipo de momento. {canal} = streamer, {jogo} = jogo.
GANCHOS = {
    "engracado": [
        "Não aguentei o final 😂",
        "O chat inteiro chorou de rir com isso 😂",
        "{canal} não esperava por essa 🤣",
        "Assiste até o fim, sério 😂",
        "Eu não consigo parar de ver isso 💀",
        "Quem riu primeiro perdeu 😂",
    ],
    "hype": [
        "Ninguém tava preparado pra isso 😱",
        "Olha a reação do {canal} 😳",
        "O chat ficou sem palavras depois disso",
        "Espera o final… 😱",
        "Eu teria gritado igual 😳",
    ],
    "jogada": [
        "Que jogada foi essa?? 🔥",
        "{canal} jogou MUITO aqui 🔥",
        "Isso foi sorte ou habilidade? 👀",
        "O chat inteiro surtou com essa jogada",
        "Jogada digna de replay 🔁",
        "Ninguém faz isso no {jogo} 🔥",
    ],
    "fail": [
        "Doeu até em mim 😭",
        "Era só não fazer isso… 😭",
        "{canal} vai querer esquecer esse momento",
        "O chat não perdoou 💀",
        "Tudo que podia dar errado deu errado 😭",
    ],
    "polemica": [
        "{canal} falou e o chat não perdoou 👀",
        "Você concorda com isso? 👀",
        "Esse assunto dividiu o chat",
        "Opinião polêmica? Comenta aí 👇",
    ],
    "": [
        "Melhor momento da live 👀",
        "Esse momento da live do {canal} 👀",
        "O chat ficou doido nessa hora",
        "Você precisa ver isso 👀",
        "Só assiste 👀",
    ],
}

CHAMADAS = [
    "Segue pra mais cortes!",
    "Comenta o que você achou 👇",
    "Marca aquele amigo que faria isso",
    "Salva pra ver de novo depois",
    "Segue pra não perder os próximos cortes",
]


def _nome_jogo(video):
    jogo = (video.get("jogo") or "").strip()
    if jogo:
        return jogo
    tags = jogo_do_video(video)
    return tags[0].lstrip("#").capitalize() if tags else "jogo"


def credito(video):
    canal = (video.get("canal") or "").strip()
    if not canal:
        return ""
    plataforma = video.get("plataforma") or ""
    onde = {"YouTube": "no YouTube", "Twitch": "na Twitch"}.get(plataforma, "na live")
    return f"🎥 {canal} {onde}"


def legendas_basicas(video, diag, numero_corte=1, n=3):
    """Monta n opções de legenda (sem hashtags) combinando gancho + chamada +
    crédito. O número do corte desloca as escolhas para não repetir a mesma
    legenda em cortes seguidos."""
    canal = (video.get("canal") or "o streamer").strip()
    ganchos = GANCHOS.get(diag.get("tipo") or "", GANCHOS[""])
    ganchos = ganchos + [g for g in GANCHOS[""] if g not in ganchos]
    cred = credito(video)
    opcoes = []
    for k in range(n):
        g = ganchos[(numero_corte * 2 + k) % len(ganchos)]
        ch = CHAMADAS[(numero_corte + k * 2) % len(CHAMADAS)]
        texto = g.format(canal=canal, jogo=_nome_jogo(video))
        partes = [texto, ch] + ([cred] if cred else [])
        opcao = "\n\n".join(partes[:1] + ["\n".join(partes[1:])])
        if opcao not in opcoes:
            opcoes.append(opcao)
    return opcoes


# ---------------------------------------------------------------- título no vídeo

TITULOS = {
    "engracado": ["NINGUÉM AGUENTOU ESSA", "O CHAT CHOROU DE RIR", "ELE NÃO ESPERAVA ISSO", "MORRI COM O FINAL"],
    "hype": ["NINGUÉM ESTAVA PRONTO", "OLHA A REAÇÃO DELE", "QUE SUSTO FOI ESSE?!", "ESPERA O FINAL"],
    "jogada": ["QUE JOGADA FOI ESSA?!", "ELE JOGOU MUITO AQUI", "SORTE OU HABILIDADE?", "JOGADA IMPOSSÍVEL"],
    "fail": ["DEU TUDO ERRADO", "DOEU ATÉ EM MIM", "ERA SÓ NÃO FAZER ISSO", "O CHAT NÃO PERDOOU"],
    "polemica": ["ELE FALOU MESMO ISSO?", "O CHAT SE DIVIDIU", "OPINIÃO POLÊMICA", "CONCORDA COM ELE?"],
    "": ["OLHA O QUE ACONTECEU", "ESSE MOMENTO DA LIVE", "VOCÊ PRECISA VER ISSO", "O CHAT FICOU DOIDO"],
}


def titulo_basico(diag, numero_corte=1):
    opcoes = TITULOS.get(diag.get("tipo") or "", TITULOS[""])
    return opcoes[(numero_corte - 1) % len(opcoes)]


# ---------------------------------------------------------------- com IA

MODELO = "claude-opus-5-5"


def _cliente(chave_api):
    import anthropic
    return anthropic.Anthropic(api_key=chave_api, max_retries=2, timeout=180)


def _texto(resposta):
    return "".join(b.text for b in resposta.content if getattr(b, "type", "") == "text")


def pesquisar_tendencias(chave_api, video):
    """Uma pesquisa na web sobre hashtags em alta no TikTok para este assunto."""
    import anthropic
    cliente = _cliente(chave_api)
    assunto = video.get("jogo") or video.get("titulo") or "lives de streamers"
    pergunta = (
        "Pesquise na web quais hashtags estão em alta AGORA no TikTok do Brasil para cortes de lives "
        f"(clipes de streamers) sobre: {assunto}. Canal: {video.get('canal') or 'desconhecido'}. "
        f"Plataforma da live: {video.get('plataforma') or 'Twitch'}.\n"
        "Quero: (1) hashtags de nicho do jogo/assunto que estão sendo usadas, (2) hashtags gerais de "
        "cortes/gaming em alta no Brasil, (3) qualquer trend do momento ligada a esse jogo ou streamer. "
        "Responda em português, em tópicos curtos, só com hashtags que você encontrou evidência de uso "
        "recente, citando de onde veio cada uma. Se não achar dados recentes, diga isso."
    )
    mensagens = [{"role": "user", "content": pergunta}]
    ferramentas = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 5}]
    resposta = None
    for _ in range(4):  # retoma se o servidor pausar a pesquisa (pause_turn)
        resposta = cliente.beta.messages.create(
            model=MODELO, max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium"},
            tools=ferramentas, messages=mensagens)
        if resposta.stop_reason != "pause_turn":
            break
        mensagens = [mensagens[0], {"role": "assistant", "content": resposta.content}]
    if resposta is None or resposta.stop_reason == "refusal":
        return ""
    return _texto(resposta)[:6000]


ESQUEMA = {
    "type": "object",
    "properties": {
        "cortes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "diagnostico": {"type": "string"},
                    "hashtags": {"type": "array", "items": {"type": "string"}},
                    "legendas": {"type": "array", "items": {"type": "string"}},
                    "titulo": {"type": "string"},
                },
                "required": ["id", "diagnostico", "hashtags", "legendas", "titulo"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["cortes"],
    "additionalProperties": False,
}


def hashtags_com_ia(chave_api, video, clipes, tendencias):
    """clipes: lista de {id, diag, mensagens(amostra), basicas}. Devolve {id: {...}}."""
    cliente = _cliente(chave_api)
    descricao = []
    for c in clipes:
        amostra = " | ".join(c["mensagens"][:40])
        descricao.append(
            f"Corte {c['id']}: tipo detectado = {c['diag']['nome']}. {c['diag']['texto']} "
            f"Duração {c.get('duracao', '?')}s. Mensagens do chat no momento: {amostra or '(sem chat)'}"
            + (f" | O que o streamer falou (transcrição automática, pode ter erros): {c['fala'][:900]}"
               if c.get("fala") else ""))
    prompt = (
        "Você ajuda um clipador brasileiro a postar cortes de lives no TikTok.\n\n"
        f"Live: \"{video.get('titulo', '')}\" | canal: {video.get('canal', '')} | "
        f"jogo: {video.get('jogo') or 'não informado'} | plataforma: {video.get('plataforma', '')}\n"
        f"Tags do vídeo original: {', '.join(video.get('tags') or []) or 'nenhuma'}\n\n"
        f"Pesquisa de hashtags em alta (feita agora na web):\n{tendencias or '(pesquisa indisponível)'}\n\n"
        "Cortes:\n" + "\n".join(descricao) + "\n\n"
        "Para cada corte, escreva um diagnóstico de 1 a 2 frases dizendo o que provavelmente aconteceu "
        "e por que pode engajar, e sugira de 4 a 7 hashtags: misture 1 ou 2 amplas em alta, 2 ou 3 de "
        "nicho do jogo/assunto e 1 do streamer. Priorize as que a pesquisa mostrou em alta, mas só se "
        "combinarem com o conteúdo: nada de hashtag de trend que não tem relação com o corte. "
        "Hashtags em minúsculas, sem espaços, começando com #.\n\n"
        "Escreva também um título curto para aparecer escrito no vídeo: até 30 caracteres, em "
        "MAIÚSCULAS, sem emojis e sem hashtags, que dê vontade de assistir até o fim sem contar o final "
        "(ex.: ELE NÃO ESPERAVA ISSO). Se houver transcrição, use o que foi dito.\n\n"
        "Escreva também 3 opções de legenda para a publicação no TikTok (o texto da descrição, sem "
        "hashtags). Cada opção: uma primeira linha curta (até 80 caracteres) que gere curiosidade sem "
        "contar o final, no tom do momento, com no máximo 2 emojis; depois uma linha em branco; depois "
        "uma chamada curta (seguir, comentar ou marcar alguém); e na última linha o crédito exatamente "
        f"assim: \"{credito(video) or 'sem crédito'}\". As 3 opções devem ser bem diferentes entre si e "
        "não podem repetir as de outros cortes. Não invente fatos que o chat e o diagnóstico não "
        "sustentam. Escreva em português do Brasil, como um clipador escreveria."
    )
    resposta = cliente.beta.messages.create(
        model=MODELO, max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": ESQUEMA}},
        messages=[{"role": "user", "content": prompt}])
    if resposta.stop_reason in ("refusal", "max_tokens"):
        raise RuntimeError("A IA não conseguiu gerar as hashtags desta vez.")
    dados = json.loads(_texto(resposta))
    saida = {}
    for item in dados.get("cortes") or []:
        tags = []
        for h in item.get("hashtags") or []:
            h = "#" + re.sub(r"[\s#]+", "", str(h)).lower()
            if len(h) > 2 and h not in tags:
                tags.append(h)
        legendas = [str(x).strip() for x in (item.get("legendas") or []) if str(x).strip()][:3]
        titulo = re.sub(r"\s+", " ", str(item.get("titulo") or "")).strip().upper()[:40]
        saida[int(item["id"])] = {"diagnostico": str(item.get("diagnostico") or ""), "hashtags": tags[:8],
                                  "legendas": legendas, "titulo": titulo}
    return saida


def testar_chave(chave_api):
    """Confere se a chave funciona, com uma chamada mínima."""
    cliente = _cliente(chave_api)
    cliente.models.retrieve(MODELO)
