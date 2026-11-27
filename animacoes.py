"""Animações originais para a metade de baixo da tela dividida.

Tudo é desenhado aqui, quadro a quadro, com física e matemática simples
(nada de vídeo de terceiros, então não há problema de direitos autorais).
Cada corte usa uma semente diferente: cores, velocidades e posições mudam.

Tipos: anel (bolinhas quicando), pendulos (onda de pêndulos),
plinko (bolinhas caindo entre pinos) e espirografo (desenho com braços girando).
"""
import math
import random
import subprocess

import cv2
import numpy as np

import cortador as c

TIPOS = {
    "anel": "Bolinhas no anel",
    "pendulos": "Onda de pêndulos",
    "plinko": "Plinko",
    "espirografo": "Espirógrafo",
}

LARG, ALT, FPS = 1080, 960, 30
SH = 4                      # subpixel: coordenadas x16 para movimento suave
ESC = 1 << SH


def _cor(h, s=0.85, v=1.0):
    """Matiz (0-360) -> BGR."""
    h = (h % 360) / 60.0
    i = int(h)
    f = h - i
    p, q, t = v * (1 - s), v * (1 - s * f), v * (1 - s * (1 - f))
    r, g, b = [(v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q)][i % 6]
    return (int(b * 255), int(g * 255), int(r * 255))


def _circulo(img, x, y, r, cor, esp=-1):
    cv2.circle(img, (int(x * ESC), int(y * ESC)), max(1, int(r * ESC)), cor, esp, cv2.LINE_AA, SH)


def _linha(img, x1, y1, x2, y2, cor, esp=2):
    cv2.line(img, (int(x1 * ESC), int(y1 * ESC)), (int(x2 * ESC), int(y2 * ESC)), cor, esp, cv2.LINE_AA, SH)


def _fundo(rng):
    """Fundo escuro com um leve degradê na cor base da animação."""
    h = rng.uniform(0, 360)
    topo = np.array(_cor(h, 0.6, 0.10), np.float32)
    base = np.array(_cor(h + 40, 0.7, 0.03), np.float32)
    t = np.linspace(0, 1, ALT, dtype=np.float32)[:, None, None]
    return np.broadcast_to(topo * (1 - t) + base * t, (ALT, LARG, 3)).astype(np.uint8).copy()


# ---------------------------------------------------------------- 1. bolinhas no anel

def _anel(rng, n_quadros):
    fundo = _fundo(rng)
    cx, cy, R = LARG / 2, ALT / 2, 400
    g = 0.32
    bolas = []
    h0 = rng.uniform(0, 360)
    for k in range(rng.randint(3, 5)):
        ang, vel = rng.uniform(0, 2 * math.pi), rng.uniform(7, 11)
        bolas.append({"x": cx + rng.uniform(-120, 120), "y": cy + rng.uniform(-150, 0),
                      "vx": vel * math.cos(ang), "vy": vel * math.sin(ang),
                      "r": 20.0, "h": h0 + k * 70})
    rastro = fundo.copy()
    brilho, h_anel = 0.0, h0
    for _ in range(n_quadros):
        rastro = cv2.addWeighted(rastro, 0.86, fundo, 0.14, 0)
        for _sub in range(2):
            for b in bolas:
                b["vy"] += g / 2
                b["x"] += b["vx"] / 2
                b["y"] += b["vy"] / 2
                dx, dy = b["x"] - cx, b["y"] - cy
                d = math.hypot(dx, dy)
                if d + b["r"] > R:
                    nx, ny = dx / d, dy / d
                    b["x"], b["y"] = cx + nx * (R - b["r"]), cy + ny * (R - b["r"])
                    vn = b["vx"] * nx + b["vy"] * ny
                    b["vx"] -= 2 * vn * nx
                    b["vy"] -= 2 * vn * ny
                    vel = math.hypot(b["vx"], b["vy"])
                    alvo = min(vel * 1.015, 24)            # ganha um pouco de energia a cada batida
                    b["vx"], b["vy"] = b["vx"] / vel * alvo, b["vy"] / vel * alvo
                    b["h"] += 28
                    b["r"] = 20.0 if b["r"] > 64 else b["r"] + 2.2
                    brilho, h_anel = 1.0, b["h"]
        for b in bolas:
            _circulo(rastro, b["x"], b["y"], b["r"], _cor(b["h"]))
        quadro = rastro.copy()
        for b in bolas:
            _circulo(quadro, b["x"], b["y"], b["r"], (255, 255, 255), 3)
        cor_anel = _cor(h_anel, 0.7, 0.55 + 0.45 * brilho)
        _circulo(quadro, cx, cy, R + 8, cor_anel, 8 + int(10 * brilho))
        brilho *= 0.9
        yield quadro


# ---------------------------------------------------------------- 2. onda de pêndulos

def _pendulos(rng, n_quadros):
    fundo = _fundo(rng)
    n = 18
    ciclo = rng.uniform(40, 60)                  # segundos até todos se alinharem de novo
    base_osc = rng.randint(30, 40)
    px, py = LARG / 2, 40
    h0 = rng.uniform(0, 360)
    amp = math.radians(rng.uniform(20, 28))
    comps = [260 + i * 33 for i in range(n)]
    rastro = fundo.copy()
    t0 = rng.uniform(0, ciclo)
    for q in range(n_quadros):
        t = t0 + q / FPS
        rastro = cv2.addWeighted(rastro, 0.80, fundo, 0.20, 0)
        quadro_pts = []
        for i in range(n):
            periodo = ciclo / (base_osc + i)
            th = amp * math.cos(2 * math.pi * t / periodo)
            x, y = px + comps[i] * math.sin(th), py + comps[i] * math.cos(th)
            quadro_pts.append((x, y, _cor(h0 + i * 360 / n)))
            _circulo(rastro, x, y, 15, quadro_pts[-1][2])
        quadro = rastro.copy()
        _linha(quadro, px - 330, py, px + 330, py, (200, 200, 200), 6)
        for x, y, cor in quadro_pts:
            _linha(quadro, px, py, x, y, (150, 150, 150), 1)
            _circulo(quadro, x, y, 17, cor)
            _circulo(quadro, x - 5, y - 5, 5, (255, 255, 255))
        yield quadro


# ---------------------------------------------------------------- 3. plinko

def _plinko(rng, n_quadros):
    fundo = _fundo(rng)
    linhas, dx, dy, topo = 11, 76, 58, 80
    r_bola = 14
    n_bins = linhas + 1
    base_y = ALT - 20
    pinos = [(LARG / 2 + (j - k / 2) * dx, topo + k * dy) for k in range(linhas) for j in range(k + 1)]
    h0 = rng.uniform(0, 360)
    intervalo = rng.choice([3, 4])
    vel_linha = rng.uniform(0.09, 0.12)        # linhas por quadro
    bolas, pilhas, spawn = [], [[] for _ in range(n_bins)], 0
    fundo_pinos = fundo.copy()
    for (x, y) in pinos:
        _circulo(fundo_pinos, x, y, 7, (220, 220, 230))
    for j in range(n_bins + 1):
        xb = LARG / 2 + (j - n_bins / 2) * dx
        _linha(fundo_pinos, xb, topo + linhas * dy + 10, xb, base_y, (90, 90, 110), 3)
    _linha(fundo_pinos, LARG / 2 - n_bins / 2 * dx, base_y, LARG / 2 + n_bins / 2 * dx, base_y, (90, 90, 110), 3)
    sumindo = 0
    for q in range(n_quadros):
        if q % intervalo == 0 and not sumindo:
            bolas.append({"idade": 0.0, "dec": [rng.random() < 0.5 for _ in range(linhas)],
                          "h": h0 + spawn * 7, "j": 0})
            spawn += 1
        quadro = fundo_pinos.copy()
        vivas = []
        for b in bolas:
            b["idade"] += vel_linha
            k = int(b["idade"])
            u = b["idade"] - k
            if k >= linhas:                                  # caiu na canaleta
                j = sum(b["dec"])
                pilhas[j].append(b["h"])
                continue
            j_ate = sum(b["dec"][:k])
            x0 = LARG / 2 + (j_ate - k / 2) * dx
            x1 = x0 + (dx / 2 if b["dec"][k] else -dx / 2)
            ease = u * u * (3 - 2 * u)
            x = x0 + (x1 - x0) * ease
            y = topo + k * dy - 14 + dy * u - 22 * math.sin(math.pi * u)   # pulinho em cada pino
            _circulo(quadro, x, y, r_bola, _cor(b["h"]))
            vivas.append(b)
        bolas = vivas
        for j, pilha in enumerate(pilhas):
            xb = LARG / 2 + (j - n_bins / 2 + 0.5) * dx
            for s, h in enumerate(pilha):
                col, lin = s % 3, s // 3
                _circulo(quadro, xb + (col - 1) * (2 * r_bola + 1), base_y - r_bola - 1 - lin * (2 * r_bola),
                         r_bola, _cor(h))
        if max(len(p) for p in pilhas) * (2 * r_bola) / 3 > (base_y - topo - linhas * dy - 40):
            sumindo = sumindo or 1
        if sumindo:                                           # canaletas cheias: esvazia e recomeça
            sumindo += 1
            alfa = min(sumindo / 20, 1)
            quadro = cv2.addWeighted(quadro, 1 - alfa, fundo_pinos, alfa, 0)
            if sumindo > 22:
                pilhas, sumindo, h0 = [[] for _ in range(n_bins)], 0, h0 + 90
        yield quadro


# ---------------------------------------------------------------- 4. espirógrafo

def _espirografo(rng, n_quadros):
    fundo = _fundo(rng)
    cx, cy = LARG / 2, ALT / 2

    def novos_bracos():
        ws = [1, rng.choice([-4, -5, 6, 7, -7, 8]), rng.choice([11, -13, 15, 17, -19])]
        rs = [rng.uniform(200, 250), rng.uniform(110, 150), rng.uniform(40, 70)]
        return list(zip(rs, ws)), rng.uniform(0, 360)

    bracos, h0 = novos_bracos()
    traco = fundo.copy()
    t, passo = 0.0, rng.uniform(0.0045, 0.0055)     # ~10 s por desenho
    anterior, sumindo = None, 0
    for _ in range(n_quadros):
        for _sub in range(4):                    # vários passos por quadro: traço contínuo
            t += passo
            x, y = cx, cy
            for r, w in bracos:
                x += r * math.cos(w * t)
                y += r * math.sin(w * t)
            if anterior:
                _linha(traco, anterior[0], anterior[1], x, y, _cor(h0 + t * 40), 4)
            anterior = (x, y)
        quadro = traco.copy()
        x, y = cx, cy
        for r, w in bracos:                      # os braços girando por cima do desenho
            nx, ny = x + r * math.cos(w * t), y + r * math.sin(w * t)
            _linha(quadro, x, y, nx, ny, (235, 235, 235), 2)
            _circulo(quadro, nx, ny, 6, (255, 255, 255))
            x, y = nx, ny
        _circulo(quadro, x, y, 10, _cor(h0 + t * 40))
        if t > 2 * math.pi + 0.05 and not sumindo:
            sumindo = 1
        if sumindo:                              # desenho completo: fica 1,5 s na tela, some e começa outro
            sumindo += 1
            t -= passo * 4                       # para de desenhar enquanto mostra o resultado
            if sumindo > 45:
                traco = cv2.addWeighted(traco, 0.88, fundo, 0.12, 0)
            if sumindo > 75:
                bracos, h0 = novos_bracos()
                traco, t, anterior, sumindo = fundo.copy(), 0.0, None, 0
        yield quadro


GERADORES = {"anel": _anel, "pendulos": _pendulos, "plinko": _plinko, "espirografo": _espirografo}


def gerar(saida, duracao, tipo="aleatoria", semente=None, progresso=None):
    """Gera um vídeo mudo (1080x960, 30 fps) com a animação. Devolve o tipo usado."""
    rng = random.Random(semente)
    if tipo not in GERADORES:
        tipo = rng.choice(list(GERADORES))
    n_quadros = int(math.ceil((duracao + 0.5) * FPS))
    proc = subprocess.Popen(
        [c.FFMPEG, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{LARG}x{ALT}",
         "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", saida],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=c._NO_WINDOW)
    try:
        for i, quadro in enumerate(GERADORES[tipo](rng, n_quadros)):
            proc.stdin.write(quadro.tobytes())
            if progresso and i % 15 == 0:
                progresso(i / n_quadros)
        proc.stdin.close()
        erro = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0:
            raise RuntimeError("Falha ao gerar a animação: " + erro[-300:])
    except BaseException:
        proc.kill()
        raise
    return tipo
