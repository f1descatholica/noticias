#!/usr/bin/env python3
"""
Monitor de Notícias - Complicit Clergy -> JSON para o Blogger
----------------------------------------------------------------
Lê a página de notícias do site, filtra por palavras-chave,
traduz título + resumo para português (Google Translate; se falhar,
tenta MyMemory como reserva; se os dois falharem, publica o texto
original), e ACUMULA o resultado em `docs/noticias.json` — notícias
antigas nunca são apagadas, só são adicionadas as novas que ainda
não estavam lá.

Também mantém um controle interno (dentro do próprio JSON) para:
- avisar (via Issue do GitHub) quando o robô parece estar sendo
  bloqueado pelo site (página sem nenhuma notícia reconhecível),
  repetindo o aviso a cada 3 dias consecutivos de bloqueio;
- avisar (via Issue do GitHub) quando o total de notícias acumuladas
  cruza 300, 325, 350... (a partir de 300, a cada 25).

Esse JSON é publicado via GitHub Pages e consumido por um
JavaScript dentro de uma página do Blogger (ver blogger_widget.html).
"""

import os
import sys
import json
import time
import requests
from bs4 import BeautifulSoup
from pathlib import Path
from datetime import datetime, timezone
from deep_translator import GoogleTranslator, MyMemoryTranslator

# ===================== CONFIGURAÇÃO =====================

URL_NOTICIAS = "https://www.complicitclergy.com/news/"

# Palavras-chave em INGLÊS (idioma original do site).
PALAVRAS_CHAVE = [
"abortion",
"abuse",
"betrayal",
"climate change",
"Communism",
"Communist",
"death penalty",
"Freemason",
"gender equality",
"internal apostasy",
"Islam",
"homosexual",
"laity",
"lay involvement",
"leo xiv",
"LGBT",
"masonic",
"naked",
"Panentheism",
"pope leo",
"Postconciliar Rome",
"pedophile",
"pachamama",
"same-sex",
"sex",
"sexual",
"Synodal Church",
"Viganò",
"women priests",
"pagan ritual",
]

# Pasta "docs" é a que o GitHub Pages publica por padrão
ARQUIVO_SAIDA = Path(__file__).parent / "docs" / "noticias.json"
ARQUIVO_ENTRADA_MANUAL = Path(__file__).parent / "entrada_manual.html"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}

# Regras dos avisos (Issue no GitHub)
LIMITE_INICIAL_VOLUME = 300   # primeiro aviso de volume acontece a partir daqui
PASSO_VOLUME = 25             # e se repete a cada 25 notícias acumuladas depois disso
DIAS_PARA_AVISO_BLOQUEIO = 3  # avisa a cada N execuções seguidas com a página "vazia"

# Regras da fila de notícias pendentes de tradução
MAX_TENTATIVAS_TRADUCAO = 5     # depois disso o robô para de insistir naquela notícia
FALHAS_SEGUIDAS_PARA_PARAR = 2  # se a tradução falhar N vezes seguidas, interrompe a execução

_tradutor_google = GoogleTranslator(source="en", target="pt")

# E-mail (opcional) que faz o MyMemory aumentar a cota gratuita diária.
# Vem do segredo MYMEMORY_EMAIL do GitHub; se não existir, funciona sem ele.
_email_mymemory = os.environ.get("MYMEMORY_EMAIL", "").strip()
if _email_mymemory:
    _tradutor_mymemory = MyMemoryTranslator(source="en-GB", target="pt-BR", email=_email_mymemory)
else:
    _tradutor_mymemory = MyMemoryTranslator(source="en-GB", target="pt-BR")


# ===================== TRADUÇÃO (Google -> MyMemory -> original) =====================

def _resposta_valida(resultado) -> bool:
    """Rejeita resposta vazia e o aviso de cota do MyMemory, que às vezes vem no lugar da tradução."""
    if not resultado or not str(resultado).strip():
        return False
    return "MYMEMORY WARNING" not in str(resultado).upper()


def traduzir(texto: str):
    """
    Traduz inglês -> português.
    1) tenta Google Translate (gratuito, via deep-translator)
    2) se falhar, tenta MyMemory (gratuito, via deep-translator)
    3) se os dois falharem, devolve None: quem chamou decide o que fazer
       (a notícia fica pendente e NÃO é publicada sem tradução)
    """
    texto = texto.strip()
    if not texto:
        return texto

    try:
        resultado = _tradutor_google.translate(texto)
        if _resposta_valida(resultado):
            return resultado
        print("  [aviso] Google devolveu resposta vazia/inválida; tentando MyMemory...")
    except Exception as e_google:
        print(f"  [aviso] Google falhou ao traduzir trecho ({e_google}); tentando MyMemory...")

    try:
        resultado = _tradutor_mymemory.translate(texto)
        if _resposta_valida(resultado):
            return resultado
        print("  [aviso] MyMemory devolveu resposta vazia/inválida.")
    except Exception as e_mymemory:
        print(f"  [aviso] MyMemory também falhou ({e_mymemory}).")

    return None


# ===================== COLETA DA PÁGINA =====================

def baixar_pagina(url: str) -> str:
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return resp.text


def extrair_noticias(html: str) -> list[dict]:
    """
    Percorre o HTML e extrai uma lista de notícias.
    Cada notícia: {titulo, link, resumo}
    """
    soup = BeautifulSoup(html, "html.parser")
    noticias = []
    vistos = set()

    # Os títulos das notícias estão em tags h4, cada uma com um <a href="...">
    for h4 in soup.find_all("h4"):
        link_tag = h4.find("a", href=True)
        if not link_tag:
            continue

        titulo = link_tag.get_text(strip=True)
        link = link_tag["href"]

        if not titulo or link in vistos:
            continue
        vistos.add(link)

        # O resumo está em <div class="pt-cv-content"> dentro do mesmo
        # bloco pai (.pt-cv-content-item) que contém o <h4>. Hoje pegamos
        # diretamente esse bloco (sem varrer múltiplos parágrafos).
        resumo = ""
        bloco_pai = h4.find_parent(class_="pt-cv-content-item")
        if bloco_pai:
            div_resumo = bloco_pai.find("div", class_="pt-cv-content")
            if div_resumo:
                resumo = div_resumo.get_text(strip=True)

        noticias.append({
            "titulo": titulo,
            "link": link,
            "resumo": resumo,
        })

    return noticias


def bate_palavra_chave(noticia: dict, palavras: list[str]) -> bool:
    texto = f"{noticia['titulo']} {noticia['resumo']}".lower()
    return any(p.lower() in texto for p in palavras)


# ===================== ACÚMULO (não apaga nada, só adiciona) =====================

def carregar_existente() -> dict:
    """Carrega o JSON já publicado, se existir. Caso contrário, começa vazio."""
    if ARQUIVO_SAIDA.exists():
        try:
            dados = json.loads(ARQUIVO_SAIDA.read_text(encoding="utf-8"))
            dados.setdefault("noticias", [])
            dados.setdefault("pendentes", [])
            dados.setdefault("controle", {})
            dados["controle"].setdefault("bloqueios_consecutivos", 0)
            dados["controle"].setdefault("ultimo_aviso_volume", 0)
            return dados
        except Exception as e:
            print(f"  [aviso] não consegui ler o JSON existente ({e}); começando do zero.")
    return {"noticias": [], "pendentes": [], "controle": {"bloqueios_consecutivos": 0, "ultimo_aviso_volume": 0}}


# ===================== FILA DE PENDENTES (só publica o que foi traduzido) =====================

def criar_pendente(n: dict) -> dict:
    """Notícia recém-encontrada, ainda sem tradução. Não aparece no blog até ser traduzida."""
    return {
        "titulo_original": n["titulo"],
        "resumo_original": n["resumo"],
        "link": n["link"],
        "adicionado_em": datetime.now(timezone.utc).isoformat(),
        "tentativas": 0,
        "titulo_pt": None,
        "resumo_pt": None,
    }


def separar_nao_traduzidas(noticias: list, pendentes: list) -> None:
    """
    Notícias já publicadas de execuções antigas, sem marca "traduzido" e com título
    igual ao original (tradução que tinha falhado), saem da lista publicada e voltam
    para a fila de pendentes. Altera as duas listas recebidas.
    """
    ficam = []
    movidas = 0
    for n in noticias:
        original = n.get("titulo_original")
        if "traduzido" not in n and original and n.get("titulo", "").strip() == original.strip():
            pendentes.append({
                "titulo_original": original,
                "resumo_original": n.get("resumo", ""),
                "link": n["link"],
                "adicionado_em": n.get("adicionado_em", datetime.now(timezone.utc).isoformat()),
                "tentativas": 0,
                "titulo_pt": None,
                "resumo_pt": None,
            })
            movidas += 1
        else:
            ficam.append(n)
    noticias[:] = ficam
    if movidas:
        print(f"  -> {movidas} notícia(s) que estavam publicadas sem tradução voltaram para a fila de pendentes.")


def processar_pendentes(pendentes: list) -> list:
    """
    Tenta traduzir as notícias pendentes (título e resumo, guardando o que já deu certo).
    - Se a tradução falhar FALHAS_SEGUIDAS_PARA_PARAR vezes seguidas, interrompe a execução
      (serviço recusando pedidos): o restante continua pendente para a próxima vez.
    - Quando algo falha, o robô faz um teste rápido com uma palavra simples: se o serviço
      responde, a falha é da notícia e gasta uma tentativa; se não responde, é o serviço
      fora do ar e nenhuma tentativa é gasta (a notícia não é "punida" por isso).
    - Notícias que atingem MAX_TENTATIVAS_TRADUCAO ficam paradas, sem publicar.
    Remove de `pendentes` as que ficaram prontas e devolve essas, no formato de publicação.
    """
    prontas = []
    falharam = []    # notícias que falharam nesta execução
    falhas_seguidas = 0
    interrompido = False

    candidatas = [p for p in pendentes if p.get("tentativas", 0) < MAX_TENTATIVAS_TRADUCAO]
    desistidas = len(pendentes) - len(candidatas)
    if desistidas:
        print(f"  -> {desistidas} notícia(s) pendente(s) atingiram o limite de tentativas e ficam paradas (não publicadas).")

    for i, p in enumerate(candidatas, 1):
        if falhas_seguidas >= FALHAS_SEGUIDAS_PARA_PARAR:
            interrompido = True
            break

        print(f"Traduzindo {i}/{len(candidatas)}: {p['titulo_original'][:60]}...")

        if p.get("titulo_pt") is None:
            titulo_pt = traduzir(p["titulo_original"])
            if titulo_pt is None:
                falhas_seguidas += 1
                falharam.append(p)
                continue
            p["titulo_pt"] = titulo_pt
            falhas_seguidas = 0

        if p.get("resumo_pt") is None:
            if not p.get("resumo_original"):
                p["resumo_pt"] = ""
            else:
                resumo_pt = traduzir(p["resumo_original"])
                if resumo_pt is None:
                    falhas_seguidas += 1
                    falharam.append(p)
                    continue
                p["resumo_pt"] = resumo_pt
                falhas_seguidas = 0

        prontas.append(p)
        time.sleep(0.5)

    if falharam:
        if traduzir("Hello") is not None:
            for p in falharam:
                p["tentativas"] = p.get("tentativas", 0) + 1
        else:
            print("  [aviso] Os serviços de tradução não responderam nem a um teste simples: "
                  "tentativas não contabilizadas (problema do serviço, não da notícia).")

    if interrompido:
        print("  [aviso] Tradução interrompida: os serviços estão recusando pedidos. "
              "As notícias restantes seguem pendentes (não publicadas) e serão tentadas na próxima execução.")

    ids_prontas = {id(p) for p in prontas}
    pendentes[:] = [p for p in pendentes if id(p) not in ids_prontas]

    return [{
        "titulo": p["titulo_pt"],
        "titulo_original": p["titulo_original"],
        "resumo": p["resumo_pt"],
        "link": p["link"],
        "adicionado_em": p["adicionado_em"],
        "traduzido": True,
    } for p in prontas]


# ===================== AVISOS (Issue no GitHub = vira email automático) =====================

def criar_issue_github(titulo: str, corpo: str) -> None:
    """
    Cria uma Issue no repositório do GitHub, o que gera notificação por
    email automaticamente. Se as credenciais não estiverem disponíveis
    (ex: rodando local, fora do GitHub Actions), apenas avisa no console
    e segue em frente — isso nunca deve travar o robô.
    """
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")

    if not token or not repo:
        print(f"  [aviso] não é possível criar Issue fora do GitHub Actions. "
              f"Título que seria enviado: {titulo}")
        return

    url = f"https://api.github.com/repos/{repo}/issues"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    payload = {"title": titulo, "body": corpo}

    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=20)
        resp.raise_for_status()
        print(f"  [ok] Issue de aviso criada: {titulo}")
    except Exception as e:
        print(f"  [aviso] falha ao criar Issue de aviso ({e}).")


def verificar_aviso_bloqueio(controle: dict, pagina_veio_vazia: bool) -> None:
    """
    Conta execuções seguidas em que a página não trouxe nenhuma notícia
    reconhecível (sinal de possível bloqueio pelo site). Avisa a cada
    N execuções seguidas nessa condição; zera a contagem assim que a
    página voltar ao normal.
    """
    if pagina_veio_vazia:
        controle["bloqueios_consecutivos"] += 1
        dias = controle["bloqueios_consecutivos"]
        if dias % DIAS_PARA_AVISO_BLOQUEIO == 0:
            criar_issue_github(
                titulo=f"[Robô de notícias] Possível bloqueio há {dias} execuções seguidas",
                corpo=(
                    f"A página {URL_NOTICIAS} voltou sem nenhuma notícia reconhecível "
                    f"em {dias} execuções seguidas do robô. Isso costuma indicar bloqueio "
                    f"anti-robô (Cloudflare/captcha) por parte do site, não falta real de "
                    f"notícias. Vale checar manualmente."
                ),
            )
    else:
        controle["bloqueios_consecutivos"] = 0


def verificar_aviso_volume(controle: dict, total_antes: int, total_agora: int) -> None:
    """
    Avisa quando o total acumulado cruza 300, 325, 350... (a partir de
    300, a cada 25). Usa o último degrau avisado, guardado no controle,
    para nunca avisar duas vezes o mesmo degrau.
    """
    if total_agora < LIMITE_INICIAL_VOLUME:
        return

    ultimo_avisado = controle["ultimo_aviso_volume"]

    # Maior degrau (múltiplo de 25, a partir de 300) já alcançado agora
    passos_acima = (total_agora - LIMITE_INICIAL_VOLUME) // PASSO_VOLUME
    degrau_atual = LIMITE_INICIAL_VOLUME + passos_acima * PASSO_VOLUME

    if degrau_atual > ultimo_avisado:
        criar_issue_github(
            titulo=f"[Robô de notícias] Acervo passou de {degrau_atual} notícias",
            corpo=(
                f"O arquivo acumulado de notícias passou de {degrau_atual} notícias "
                f"(total atual: {total_agora}). Este é apenas um aviso informativo de "
                f"volume, sem nenhuma ação necessária."
            ),
        )
        controle["ultimo_aviso_volume"] = degrau_atual


# ===================== PROGRAMA PRINCIPAL =====================

def main():
    conteudo_manual = ""
    if ARQUIVO_ENTRADA_MANUAL.exists():
        conteudo_manual = ARQUIVO_ENTRADA_MANUAL.read_text(encoding="utf-8").strip()

    usando_entrada_manual = bool(conteudo_manual)

    if usando_entrada_manual:
        print(f"[{datetime.now():%Y-%m-%d %H:%M}] Usando conteúdo colado manualmente em {ARQUIVO_ENTRADA_MANUAL.name} "
              f"(pulando o download da internet).")
        html = conteudo_manual
        # Esvazia imediatamente, para não reprocessar o mesmo conteúdo no futuro
        ARQUIVO_ENTRADA_MANUAL.write_text("", encoding="utf-8")
    else:
        print(f"[{datetime.now():%Y-%m-%d %H:%M}] Baixando página: {URL_NOTICIAS}")
        html = baixar_pagina(URL_NOTICIAS)

    # Diagnóstico: ajuda a identificar se o site está bloqueando o robô
    # (ex: Cloudflare, captcha) em vez de retornar a página real.
    print(f"  -> HTML recebido: {len(html)} caracteres.")
    print(f"  -> Primeiros 300 caracteres do HTML recebido:")
    print("  " + "-" * 60)
    print(html[:300].replace("\n", " "))
    print("  " + "-" * 60)
    if "cloudflare" in html.lower() or "captcha" in html.lower() or "checking your browser" in html.lower():
        print("  [AVISO] O HTML recebido parece ser uma página de bloqueio/desafio anti-bot, não o conteúdo real do site.")

    print("Extraindo notícias da página...")
    todas = extrair_noticias(html)
    print(f"  -> {len(todas)} notícias encontradas na página.")

    # Carrega o que já foi publicado antes (inclui o controle de avisos)
    dados_existentes = carregar_existente()
    noticias_existentes = dados_existentes["noticias"]
    controle = dados_existentes["controle"]
    pendentes = dados_existentes["pendentes"]

    # Notícias antigas publicadas sem tradução voltam para a fila de pendentes
    separar_nao_traduzidas(noticias_existentes, pendentes)

    # Sinal de possível bloqueio: a página não trouxe NENHUMA notícia
    # reconhecível (diferente de "nenhuma bateu com as palavras-chave").
    if usando_entrada_manual:
        # Conteúdo colado manualmente não reflete o estado real do site,
        # então não conta para a contagem de dias bloqueado.
        print("  -> Verificação de bloqueio ignorada nesta execução (conteúdo veio colado manualmente).")
    else:
        pagina_veio_vazia = len(todas) == 0
        verificar_aviso_bloqueio(controle, pagina_veio_vazia)

    filtradas = [n for n in todas if bate_palavra_chave(n, PALAVRAS_CHAVE)]
    print(f"  -> {len(filtradas)} notícias batem com as palavras-chave: {PALAVRAS_CHAVE}")

    links_existentes = {n["link"] for n in noticias_existentes} | {p["link"] for p in pendentes}
    novas = [n for n in filtradas if n["link"] not in links_existentes]
    print(f"  -> {len(novas)} são novas (ainda não vistas pelo robô).")

    # Notícias novas entram na fila de pendentes (à frente das mais antigas) e só são
    # publicadas depois de traduzidas.
    pendentes[:0] = [criar_pendente(n) for n in novas]

    if pendentes:
        print(f"  -> {len(pendentes)} notícia(s) na fila de tradução.")
    publicadas_agora = processar_pendentes(pendentes)

    # Acumula: as recém-traduzidas vão para o TOPO da lista publicada (mais recentes
    # primeiro), seguidas das que já existiam. Nada publicado é removido.
    total_antes = len(noticias_existentes)
    lista_final = publicadas_agora + noticias_existentes
    total_agora = len(lista_final)

    if publicadas_agora:
        verificar_aviso_volume(controle, total_antes, total_agora)

    agora = datetime.now(timezone.utc).isoformat()
    saida = {
        "atualizado_em": agora if publicadas_agora else dados_existentes.get("atualizado_em", agora),
        "ultima_verificacao": agora,
        "fonte": URL_NOTICIAS,
        "palavras_chave": PALAVRAS_CHAVE,
        "total_noticias": total_agora,
        "noticias": lista_final,
        "pendentes": pendentes,
        "controle": controle,
    }

    ARQUIVO_SAIDA.parent.mkdir(parents=True, exist_ok=True)
    ARQUIVO_SAIDA.write_text(
        json.dumps(saida, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nJSON atualizado: {ARQUIVO_SAIDA}")
    print(f"  -> {len(novas)} notícia(s) nova(s) encontrada(s) nesta execução.")
    print(f"  -> {len(publicadas_agora)} notícia(s) traduzida(s) e publicada(s) agora.")
    print(f"  -> {len(pendentes)} notícia(s) ainda pendente(s) de tradução (não publicadas).")
    print(f"  -> {total_agora} notícia(s) publicadas no total (acumulado).")


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException as e:
        print(f"Erro ao acessar o site: {e}", file=sys.stderr)
        sys.exit(1)
