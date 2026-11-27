"""Atualização automática pelo GitHub.

Baixa a versão mais nova do repositório, guarda uma cópia da versão atual
(para poder voltar) e substitui os arquivos do programa. Os cortes, a chave
da IA (config.json) e as bibliotecas instaladas (.venv) não são tocados.
"""
import json
import os
import shutil
import tempfile
import urllib.request
import zipfile

REPOSITORIO = "Victor-211/cortador-de-lives"
RAMO = "main"
AQUI = os.path.dirname(os.path.abspath(__file__))
BACKUP = os.path.join(AQUI, "_versao_anterior")
# nunca substituídos nem apagados pela atualização
PROTEGIDOS = {".venv", "cortes", "config.json", "_versao_anterior", ".git", "__pycache__", "modelos"}


def versao_local():
    try:
        with open(os.path.join(AQUI, "versao.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"versao": "0.0.0", "novidades": []}


def _numeros(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def _baixar(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "cortador-de-lives", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def verificar():
    """Devolve {atual, nova, novidades, disponivel} sem baixar o programa."""
    local = versao_local()
    url = f"https://raw.githubusercontent.com/{REPOSITORIO}/{RAMO}/versao.json"
    remoto = json.loads(_baixar(url).decode("utf-8"))
    return {
        "atual": local.get("versao"),
        "nova": remoto.get("versao"),
        "novidades": remoto.get("novidades") or [],
        "disponivel": _numeros(remoto.get("versao")) > _numeros(local.get("versao")),
    }


def tem_backup():
    return os.path.isfile(os.path.join(BACKUP, "versao.json"))


def _copiar_programa(origem, destino, apagar_extras):
    """Copia os arquivos do programa de origem para destino. O iniciar.bat
    vai como iniciar.bat.novo, porque não dá para trocar um .bat em uso."""
    nomes = {n for n in os.listdir(origem) if n not in PROTEGIDOS}
    if apagar_extras:
        for n in os.listdir(destino):
            if n not in PROTEGIDOS and n not in nomes and n != "iniciar.bat.novo":
                alvo = os.path.join(destino, n)
                shutil.rmtree(alvo) if os.path.isdir(alvo) else os.remove(alvo)
    for n in nomes:
        de = os.path.join(origem, n)
        para = os.path.join(destino, "iniciar.bat.novo" if n == "iniciar.bat" else n)
        if os.path.isdir(de):
            shutil.rmtree(para, ignore_errors=True)
            shutil.copytree(de, para)
        else:
            shutil.copy2(de, para)


def atualizar():
    """Baixa e instala a versão do GitHub. Devolve a versão instalada."""
    dados = _baixar(f"https://github.com/{REPOSITORIO}/archive/refs/heads/{RAMO}.zip", timeout=120)
    temp = tempfile.mkdtemp(prefix="cortador_")
    try:
        arq = os.path.join(temp, "novo.zip")
        with open(arq, "wb") as f:
            f.write(dados)
        with zipfile.ZipFile(arq) as z:
            z.extractall(os.path.join(temp, "x"))
        pastas = os.listdir(os.path.join(temp, "x"))
        if len(pastas) != 1:
            raise RuntimeError("O pacote baixado veio num formato inesperado.")
        novo = os.path.join(temp, "x", pastas[0])
        for obrigatorio in ("app.py", "cortador.py", "interface.html", "versao.json"):
            if not os.path.isfile(os.path.join(novo, obrigatorio)):
                raise RuntimeError("O pacote baixado está incompleto. Nada foi alterado.")
        # guarda a versão atual para poder voltar
        shutil.rmtree(BACKUP, ignore_errors=True)
        os.makedirs(BACKUP)
        _copiar_programa(AQUI, BACKUP, apagar_extras=False)
        bat_backup = os.path.join(BACKUP, "iniciar.bat.novo")
        if os.path.exists(bat_backup):
            os.replace(bat_backup, os.path.join(BACKUP, "iniciar.bat"))
        _copiar_programa(novo, AQUI, apagar_extras=True)
        with open(os.path.join(novo, "versao.json"), encoding="utf-8") as f:
            return json.load(f).get("versao")
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def voltar_versao():
    if not tem_backup():
        raise RuntimeError("Não há versão anterior guardada.")
    _copiar_programa(BACKUP, AQUI, apagar_extras=True)
    shutil.rmtree(BACKUP, ignore_errors=True)
    return versao_local().get("versao")
