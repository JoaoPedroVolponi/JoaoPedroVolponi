#!/usr/bin/env python3
"""Gera o painel animado do perfil: SVGs com dados do GitHub, sem dependências.

Uso:
    USUARIO=login GITHUB_TOKEN=... [PAINEL_TOKEN=...] python3 scripts/painel.py [pasta]

PAINEL_TOKEN é opcional e inclui os repositórios privados nas contas.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass
from html import escape
from pathlib import Path

# ───────────── Personalização ─────────────

STACKS = [
    ("Swift", "iOS"), ("SwiftUI", "iOS"),
    ("TypeScript", "front"), ("React", "front"),
    ("Next.js", "front"), ("Angular", "front"),
    ("Tailwind", "front"), ("Nest.js", "back"),
    ("MySQL", "back"), ("Figma", "design"),
]

IGNORAR_LINGUAGENS = {"Jupyter Notebook"}
MAX_LINGUAGENS = 5  # as demais viram "Outras"
MAX_ANOS = 5        # barras no gráfico de evolução

VELOCIDADE_COBRA = 150  # px por segundo
TAMANHO_COBRA = 1.5     # comprimento final, em larguras do calendário

TEMAS = {
    "dark": {
        "fundo": "#0b0f16", "linha": "#1b2330", "texto": "#e8edf4", "suave": "#8a96a8",
        "destaque": "#3d8bfd", "barra": "#1d56ad", "cobra": "#3ddc84",
        "niveis": ["#151c27", "#153566", "#1d56ad", "#3d8bfd", "#a9ceff"],
    },
    "light": {
        "fundo": "#ffffff", "linha": "#e6eaf0", "texto": "#141a22", "suave": "#5b6675",
        "destaque": "#1f6fe5", "barra": "#bcd6fb", "cobra": "#12a150",
        "niveis": ["#eef1f5", "#bcd6fb", "#74abf5", "#1f6fe5", "#0d3f8f"],
    },
}

MESES = "jan fev mar abr mai jun jul ago set out nov dez".split()
MONO = "ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,monospace"
SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"


# ───────────── Dados do GitHub ─────────────

@dataclass
class Dados:
    dias: list[tuple[str, int]]  # últimos 12 meses: (data ISO, contribuições)
    anos: dict[int, int]         # contribuições por ano, desde o primeiro
    seguidos: int                # sequência atual de dias com atividade
    recorde: int                 # maior número de contribuições em um dia
    prs: int                     # pull requests aceitos
    projetos: int                # repositórios próprios, sem forks
    linguagens: dict[str, int]   # bytes de código por linguagem


class GitHub:
    URL = "https://api.github.com"
    TENTATIVAS = 3

    def __init__(self, usuario: str, token: str, inclui_privados: bool):
        self.usuario = usuario
        self.token = token
        self.inclui_privados = inclui_privados

    def pedir(self, caminho: str, corpo: dict | None = None):
        """Chama a API e repete em falhas passageiras (rede ou erro 5xx)."""
        pedido = urllib.request.Request(
            self.URL + caminho,
            data=json.dumps(corpo).encode() if corpo else None,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "painel-perfil",
            },
        )
        for tentativa in range(1, self.TENTATIVAS + 1):
            try:
                with urllib.request.urlopen(pedido, timeout=30) as resposta:
                    return json.load(resposta)
            except (urllib.error.URLError, TimeoutError) as erro:
                definitivo = isinstance(erro, urllib.error.HTTPError) and erro.code < 500
                if definitivo or tentativa == self.TENTATIVAS:
                    raise
                time.sleep(2 ** tentativa)

    def contribuicoes(self, campos: str, ano: int | None = None) -> dict:
        faixa = f'(from:"{ano}-01-01T00:00:00Z",to:"{ano}-12-31T23:59:59Z")' if ano else ""
        consulta = (
            "query($login:String!){user(login:$login){contributionsCollection%s{%s "
            "contributionCalendar{weeks{contributionDays{date contributionCount}}}}}}"
        ) % (faixa, campos)
        resposta = self.pedir(
            "/graphql", {"query": consulta, "variables": {"login": self.usuario}})
        if resposta.get("errors") or not resposta["data"]["user"]:
            raise RuntimeError(f"consulta recusada: {resposta.get('errors')}")
        return resposta["data"]["user"]["contributionsCollection"]

    def repositorios(self) -> list[dict]:
        """Repositórios do usuário, sem forks."""
        base = ("/user/repos?affiliation=owner" if self.inclui_privados
                else f"/users/{self.usuario}/repos?type=owner")
        repos, pagina = [], 1
        while True:
            lote = self.pedir(f"{base}&per_page=100&page={pagina}")
            repos += lote
            if len(lote) < 100:
                return [repo for repo in repos if not repo["fork"]]
            pagina += 1

    def linguagens(self, repos: list[dict]) -> Counter:
        total = Counter()
        for repo in repos:
            try:
                total.update(self.pedir(f"/repos/{repo['full_name']}/languages"))
            except urllib.error.HTTPError as erro:
                # não mostra o nome: o log é público e o repositório pode ser privado
                print(f"aviso: um repositório foi ignorado (HTTP {erro.code})")
        for nome in IGNORAR_LINGUAGENS:
            total.pop(nome, None)
        return total

    def prs_aceitos(self) -> int:
        busca = urllib.parse.quote(f"author:{self.usuario} type:pr is:merged")
        try:
            return self.pedir(f"/search/issues?q={busca}&per_page=1")["total_count"]
        except urllib.error.HTTPError as erro:
            print(f"aviso: não deu para contar os PRs (HTTP {erro.code})")
            return 0

    def coletar(self) -> Dados:
        recente = self.contribuicoes("contributionYears")
        dias = listar_dias(recente)
        historico = dict(dias)
        for ano in recente["contributionYears"]:
            historico.update(listar_dias(self.contribuicoes("", ano)))
        hoje = dias[-1][0]
        historico = sorted((data, n) for data, n in historico.items() if data <= hoje)

        anos = Counter()
        for data, n in historico:
            anos[int(data[:4])] += n
        primeiro = min(recente["contributionYears"])
        repos = self.repositorios()
        return Dados(
            dias=dias,
            anos={ano: n for ano, n in anos.items() if ano >= primeiro},
            seguidos=dias_seguidos(historico),
            recorde=max(n for _, n in historico),
            prs=self.prs_aceitos(),
            projetos=len(repos),
            linguagens=self.linguagens(repos),
        )


def listar_dias(colecao: dict) -> list[tuple[str, int]]:
    return [(dia["date"], dia["contributionCount"])
            for semana in colecao["contributionCalendar"]["weeks"]
            for dia in semana["contributionDays"]]


def dias_seguidos(dias: list[tuple[str, int]]) -> int:
    """Sequência até hoje. Hoje só entra se já teve atividade, pois não acabou."""
    if dias and dias[-1][1] == 0:
        dias = dias[:-1]
    sequencia = 0
    for _, n in reversed(dias):
        if n == 0:
            break
        sequencia += 1
    return sequencia


# ───────────── Preparação ─────────────

def numero(n: float) -> str:
    return f"{n:,.0f}".replace(",", ".")


def porcentagem(fracao: float) -> str:
    return "<1%" if fracao < .01 else f"{fracao * 100:.0f}%"


def metricas(dados: Dados) -> list[tuple[str, str]]:
    """Os quatro números menores do topo. Os últimos só entram se faltar algum."""
    opcoes = [
        (dados.seguidos, "dias seguidos"),
        (len(STACKS), "stacks"),
        (dados.prs, "PRs aceitos"),
        (dados.projetos, "projetos no GitHub"),
        (dados.recorde, "recorde em um dia"),
        (sum(n for _, n in dados.dias), "contribuições no ano"),
    ]
    return [(numero(valor), rotulo) for valor, rotulo in opcoes if valor][:4]


def ranking(linguagens: dict[str, int]) -> list[tuple[str, float]]:
    """Linguagens mais usadas e a fração de cada uma; o resto vira "Outras"."""
    total = sum(linguagens.values())
    if not total:
        return []
    ordem = sorted(linguagens.items(), key=lambda item: -item[1])
    principais = [(nome, n / total) for nome, n in ordem[:MAX_LINGUAGENS]]
    resto = sum(n for _, n in ordem[MAX_LINGUAGENS:]) / total
    return principais + ([("Outras", resto)] if resto >= .001 else [])


def caminho_aleatorio(colunas: int, linhas: int, semente: str) -> list[tuple[int, int]]:
    """Sorteia um caminho que visita cada célula uma única vez, sem se cruzar.

    Parte de um zigue-zague e o embaralha com o algoritmo "backbite": a ponta
    se liga a uma vizinha qualquer e o trecho que formaria um laço é invertido.
    As duas pontas terminam em alguma borda, para a cobrinha entrar e sair.
    """
    sorteio = random.Random(semente)
    caminho = [(c, l if c % 2 == 0 else linhas - 1 - l)
               for c in range(colunas) for l in range(linhas)]

    def embaralhar_ponta():
        c, l = caminho[-1]
        vizinhas = [
            (x, y) for x, y in ((c + 1, l), (c - 1, l), (c, l + 1), (c, l - 1))
            if 0 <= x < colunas and 0 <= y < linhas and (x, y) != caminho[-2]
        ]
        i = caminho.index(sorteio.choice(vizinhas))
        caminho[i + 1:] = caminho[:i:-1]

    def na_borda(celula):
        return celula[0] in (0, colunas - 1) or celula[1] in (0, linhas - 1)

    for _ in range(40):
        for _ in range(colunas * linhas):
            embaralhar_ponta()
        caminho.reverse()
    for _ in range(2):
        while not na_borda(caminho[-1]):
            embaralhar_ponta()
        caminho.reverse()
    return caminho


# ───────────── Desenho ─────────────

class Painel:
    """Monta um SVG. Cada seção soma seus elementos, defs e CSS e devolve onde termina."""

    def __init__(self, dados: Dados, tema: str, compacto: bool):
        self.dados = dados
        self.cor = TEMAS[tema]
        self.compacto = compacto
        self.largura = 400 if compacto else 840
        self.margem = 20 if compacto else 24
        self.coluna = self.largura if compacto else self.largura / 2
        self.hoje = dt.date.fromisoformat(dados.dias[-1][0])
        self.corpo: list[str] = []
        self.defs: list[str] = []
        self.css: list[str] = []

    # Peças básicas

    def texto(self, x, y, conteudo, classe="", ancora=""):
        classe = f' class="{classe}"' if classe else ""
        ancora = f' text-anchor="{ancora}"' if ancora else ""
        self.corpo.append(
            f'<text x="{x:g}" y="{y:g}"{classe}{ancora}>{escape(str(conteudo))}</text>')

    def linha(self, x1, y1, x2, y2):
        self.corpo.append(f'<path class="linha" d="M{x1:g} {y1:g}L{x2:g} {y2:g}"/>')

    def cruz(self, x, y):
        self.corpo.append(f'<path class="cruz" d="M{x - 4:g} {y:g}h8M{x:g} {y - 4:g}v8"/>')

    def abrir_entrada(self, atraso):
        self.corpo.append(f'<g class="entra" style="animation-delay:{atraso:.2f}s">')

    def fechar(self):
        self.corpo.append("</g>")

    # Seções

    def topo(self) -> float:
        """Total de contribuições, evolução por ano e quatro métricas em grade."""
        altura = 156 if self.compacto else 168
        self.abrir_entrada(0)
        self.texto(self.margem, altura / 2 + 8, numero(sum(self.dados.anos.values())), "total")
        self.texto(self.margem, altura / 2 + 32, "contribuições")
        self.texto(self.margem, altura / 2 + 48, f"desde {min(self.dados.anos)}")
        self.fechar()
        self.barras_por_ano(altura)

        if self.compacto:
            x0, y0, celula_l, celula_a = 0, altura, self.largura / 2, 80
        else:
            x0, y0, celula_l, celula_a = self.coluna, 0, self.largura / 4, altura / 2
        for i, (valor, rotulo) in enumerate(metricas(self.dados)):
            x = x0 + i % 2 * celula_l + self.margem
            y = y0 + i // 2 * celula_a + celula_a / 2
            self.abrir_entrada(.2 + i * .12)
            self.texto(x, y + 3, valor, "metrica")
            self.texto(x, y + 23, rotulo)
            self.fechar()

        fim = y0 + 2 * celula_a
        meio_x, meio_y = x0 + celula_l, y0 + celula_a
        self.linha(meio_x, y0, meio_x, fim)
        self.linha(x0, meio_y, self.largura, meio_y)
        if self.compacto:
            self.linha(0, altura, self.largura, altura)
        else:
            self.linha(self.coluna, 0, self.coluna, fim)
        self.linha(0, fim, self.largura, fim)
        self.cruz(meio_x, meio_y)
        self.cruz(meio_x, fim)
        if not self.compacto:
            self.cruz(self.coluna, fim)

        self.css.append(f"""
.total{{font:700 {48 if self.compacto else 50}px {SANS};letter-spacing:-.035em;fill:{self.cor['texto']}}}
.metrica{{font:600 26px {SANS};letter-spacing:-.02em;fill:{self.cor['texto']}}}
.valor{{font-size:11px;fill:{self.cor['texto']}}}
.ano{{font-size:11px}}
.coluna{{transform-box:fill-box;transform-origin:bottom;animation:subir .9s cubic-bezier(.2,.7,.2,1) backwards}}
@keyframes subir{{from{{transform:scaleY(0)}}}}""")
        return fim

    def barras_por_ano(self, altura):
        anos = sorted(self.dados.anos.items())
        if len(anos) > 1 and anos[-1][0] == self.hoje.year and self.hoje.month == 1:
            anos.pop()  # em janeiro, a barra do ano novo ainda não diz nada
        anos = anos[-MAX_ANOS:]

        inicio, vao = (182 if self.compacto else 190), 8
        largura = (self.coluna - self.margem - inicio - vao * (len(anos) - 1)) / len(anos)
        base, altura_max = altura - 38, altura - 80
        pico = max(n for _, n in anos) or 1
        for i, (ano, n) in enumerate(anos):
            x, h = inicio + i * (largura + vao), max(3, altura_max * n / pico)
            destaque = n == pico or i == len(anos) - 1
            em_andamento = ano == self.hoje.year and self.hoje.month < 12
            opacidade = ' opacity=".55"' if em_andamento else ""
            self.corpo.append(
                f'<rect class="coluna" style="animation-delay:{.3 + i * .14:.2f}s" '
                f'x="{x:.1f}" y="{base - h:.1f}" width="{largura:.1f}" height="{h:.1f}" rx="2" '
                f'fill="{self.cor["destaque" if destaque else "barra"]}"'
                f'{opacidade}/>')
            centro = x + largura / 2
            self.abrir_entrada(.9 + i * .14)
            self.texto(centro, base - h - 7, numero(n), "valor", "middle")
            self.fechar()
            self.texto(centro, base + 17, ano, "ano", "middle")

    def calendario(self, y0) -> float:
        """Contribuições dia a dia, que a cobrinha come."""
        semanas = self.agrupar_semanas()
        vao = 3
        passo = (self.largura - 2 * self.margem + vao) / len(semanas)
        lado = passo - vao
        topo = y0 + 44
        fim = topo + 7 * passo + self.margem - vao
        self.rotulos_dos_meses(semanas, passo, y0 + 30)

        # o teto no percentil 95 evita que um dia fora da curva apague os outros
        ativos = sorted(n for _, n in self.dados.dias if n)
        teto = ativos[int(len(ativos) * .95)] if ativos else 1
        vazias, cheias = [], []
        for c, semana in enumerate(semanas):
            cheias.append(f'<g class="semana" style="animation-delay:{c * .022:.2f}s">')
            for dia_da_semana, _, n in semana:
                celula = (f'<rect x="{self.margem + c * passo:.1f}" '
                          f'y="{topo + dia_da_semana * passo:.1f}" '
                          f'width="{lado:.1f}" height="{lado:.1f}" rx="2"')
                vazias.append(celula + "/>")
                if n:
                    nivel = min(4, math.ceil(4 * n / teto))
                    cheias.append(f'{celula} fill="{self.cor["niveis"][nivel]}"/>')
            cheias.append("</g>")
        self.corpo.append(f'<g fill="{self.cor["niveis"][0]}">{"".join(vazias)}</g>')
        self.corpo.append(f'<g mask="url(#comidos)">{"".join(cheias)}</g>')
        self.css.append("""
.semana{animation:cair .6s ease-out backwards}
@keyframes cair{from{opacity:0;transform:translateY(-10px)}}""")

        self.cobrinha(len(semanas), passo, lado, topo, y0, fim)
        self.linha(0, fim, self.largura, fim)
        return fim

    def agrupar_semanas(self) -> list[list[tuple[int, str, int]]]:
        """Dias agrupados por semana, de domingo a sábado: (dia da semana, data, n)."""
        primeiro = dt.date.fromisoformat(self.dados.dias[0][0])
        deslocamento = (primeiro.weekday() + 1) % 7
        semanas = {}
        for i, (data, n) in enumerate(self.dados.dias, deslocamento):
            semanas.setdefault(i // 7, []).append((i % 7, data, n))
        semanas = list(semanas.values())
        return semanas[-26:] if self.compacto else semanas

    def rotulos_dos_meses(self, semanas, passo, y):
        anterior, ultimo_x = None, -math.inf
        for c, semana in enumerate(semanas):
            x = self.margem + c * passo
            _, mes, dia = semana[0][1].split("-")
            cabe = x - ultimo_x > 30 and x < self.largura - self.margem - 20
            # um mês que já começa no fim só empurraria o rótulo do seguinte
            if mes != anterior and cabe and (anterior or int(dia) <= 14):
                self.texto(x, y, MESES[int(mes) - 1])
                ultimo_x = x
            anterior = mes

    def cobrinha(self, colunas, passo, lado, topo, secao_y0, secao_y1):
        """Percorre um caminho sorteado a cada dia e cresce enquanto come.

        O corpo é um traço (stroke-dasharray) que desliza pelo caminho. Uma
        máscara que segue a mesma linha esconde as células já comidas.
        """
        fora = 24

        def centro(c, l):
            return self.margem + lado / 2 + c * passo, topo + lado / 2 + l * passo

        def porta(c, l):
            """Ponto fora da seção, em linha reta com uma célula da borda."""
            x, y = centro(c, l)
            if c == 0:
                return -fora, y
            if c == colunas - 1:
                return self.largura + fora, y
            return x, (secao_y0 - fora if l == 0 else secao_y1 + fora)

        caminho = caminho_aleatorio(colunas, 7, self.hoje.isoformat())
        pontos = [porta(*caminho[0]), *(centro(*celula) for celula in caminho),
                  porta(*caminho[-1])]
        # basta guardar as curvas
        pontos = [pontos[0]] + [
            b for a, b, c in zip(pontos, pontos[1:], pontos[2:])
            if not (a[0] == b[0] == c[0] or a[1] == b[1] == c[1])
        ] + [pontos[-1]]
        trechos = list(zip(pontos, pontos[1:]))
        percorrido = [0]
        for (xa, ya), (xb, yb) in trechos:
            percorrido.append(percorrido[-1] + abs(xb - xa) + abs(yb - ya))
        total = percorrido[-1]

        # ciclo: come tudo, termina de sair, os commits voltam, pausa
        comendo = total / (VELOCIDADE_COBRA * (.63 if self.compacto else 1))
        saindo, voltando, pausa = 2.5, 1.6, 2.4
        ciclo = comendo + saindo + voltando + pausa
        comeu = 100 * comendo / ciclo
        saiu = 100 * (comendo + saindo) / ciclo
        voltou = 100 * (comendo + saindo + voltando) / ciclo

        rota = "".join(
            f"{d / total * comeu:.3f}%{{transform:translate({x:.1f}px,{y:.1f}px)}}"
            for d, (x, y) in zip(percorrido, pontos))
        rota += "100%{{transform:translate({:.1f}px,{:.1f}px)}}".format(*pontos[-1])
        giros = "".join(
            f"{d / total * comeu:.3f}%{{transform:rotate({direcao(a, b)}deg)}}"
            for d, (a, b) in zip(percorrido, trechos))

        desenho = "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in pontos)
        r = lado * .62  # metade da largura da cabeça
        olhos = "".join(
            f'<circle cx="{r * .45:.1f}" cy="{s * r * .48:.1f}" r="{r * .33:.1f}" fill="#fff"/>'
            f'<circle cx="{r * .58:.1f}" cy="{s * r * .48:.1f}" r="{r * .17:.1f}" fill="#0b0f16"/>'
            for s in (-1, 1))
        self.corpo.append(
            f'<g class="cobra" clip-path="url(#calendario)"><path class="tronco" d="{desenho}"/>'
            f'<g class="cabeca"><g class="giro">'
            f'<path class="lingua" d="M{r * .9:.1f} 0h{r * .7:.1f}l2.5-2m-2.5 2l2.5 2"/>'
            f'<rect x="{-r:.1f}" y="{-r:.1f}" width="{2.3 * r:.1f}" height="{2 * r:.1f}" '
            f'rx="{r * .85:.1f}" fill="{self.cor["cobra"]}"/>{olhos}</g></g></g>')
        self.defs.append(
            f'<clipPath id="calendario"><rect y="{secao_y0:g}" width="{self.largura}" '
            f'height="{secao_y1 - secao_y0:.1f}"/></clipPath>\n'
            f'<mask id="comidos" maskUnits="userSpaceOnUse" x="0" y="{secao_y0:g}" '
            f'width="{self.largura}" height="{secao_y1 - secao_y0:.1f}">'
            f'<rect y="{secao_y0:g}" width="{self.largura}" height="{secao_y1 - secao_y0:.1f}" '
            f'fill="#fff"/><path class="rastro" d="{desenho}"/></mask>')

        vazio = f"{3 * total:.0f}"  # intervalo longo o bastante para o traço não se repetir
        menor, maior = lado * 1.5, TAMANHO_COBRA * (colunas - 1) * passo
        tempo = f"{ciclo:.2f}s linear 2.2s infinite"
        self.css.append(f"""
.tronco{{fill:none;stroke:{self.cor['cobra']};stroke-width:{lado * .74:.1f};stroke-linecap:round;stroke-linejoin:round;stroke-dasharray:0 {vazio};animation:tronco {tempo} backwards}}
.cabeca{{transform:translate(-99px,0);animation:rota {tempo}}}
.giro{{animation:giro {tempo.replace('linear', 'step-end')}}}
.lingua{{fill:none;stroke:#ff5d6c;stroke-width:1.4;animation:lingua 1.1s step-end infinite}}
.rastro{{fill:none;stroke:#000;stroke-width:{passo:.2f};stroke-dasharray:{total:.1f} {vazio};stroke-dashoffset:{total:.1f};animation:rastro {tempo}}}
@keyframes tronco{{
0%{{stroke-dasharray:{menor:.1f} {vazio};stroke-dashoffset:{menor:.1f}}}
{comeu:.3f}%{{stroke-dasharray:{maior:.1f} {vazio};stroke-dashoffset:{maior - total:.1f}}}
{saiu:.3f}%,100%{{stroke-dasharray:{maior:.1f} {vazio};stroke-dashoffset:{-total - lado:.1f}}}}}
@keyframes rastro{{
0%{{stroke-dashoffset:{total:.1f}}}
{comeu:.3f}%,{saiu:.3f}%{{stroke-dashoffset:0}}
{voltou:.3f}%,100%{{stroke-dashoffset:{total:.1f}}}}}
@keyframes rota{{{rota}}}
@keyframes giro{{{giros}}}
@keyframes lingua{{0%{{opacity:0}}70%{{opacity:1}}}}""")

    def linguagens(self, y0) -> float:
        """Barras horizontais, proporcionais à linguagem mais usada."""
        direita = self.coluna - self.margem
        trilho = direita - self.margem
        self.texto(self.margem, y0 + 34, "linguagens")
        lista = ranking(self.dados.linguagens)
        if not lista:
            self.texto(self.margem, y0 + 62, "sem dados ainda", "nome")
        maior = max((fracao for _, fracao in lista), default=1)
        for i, (nome, fracao) in enumerate(lista):
            y = y0 + 62 + i * 29
            cor = self.cor["suave" if nome == "Outras" else "destaque"]
            self.texto(self.margem, y, nome, "nome")
            self.texto(direita, y, porcentagem(fracao), ancora="end")
            barra = f'x="{self.margem}" y="{y + 8:.1f}" height="3" rx="1.5"'
            self.corpo.append(
                f'<rect {barra} width="{trilho:g}" fill="{self.cor["niveis"][0]}"/>'
                f'<rect {barra} width="{max(3, trilho * fracao / maior):.1f}" fill="{cor}" '
                f'class="barra" style="animation-delay:{.5 + i * .12:.2f}s"/>')
        self.css.append("""
.barra{transform-box:fill-box;transform-origin:left;animation:crescer 1.1s cubic-bezier(.2,.7,.2,1) backwards}
@keyframes crescer{from{transform:scaleX(0)}}""")
        return y0 + 62 + max(1, len(lista)) * 29

    def stacks(self, x0, y0) -> float:
        """Grade de duas colunas que acende um item por vez."""
        self.texto(x0 + self.margem, y0 + 34, "stacks")
        linhas = math.ceil(len(STACKS) / 2)
        esquerda, topo = x0 + self.margem, y0 + 48
        celula_l, celula_a = (self.coluna - 2 * self.margem) / 2, 34
        divisorias = "".join(f"M{esquerda:g} {topo + i * celula_a:g}h{2 * celula_l:g}"
                             for i in range(1, linhas))
        self.corpo.append(
            f'<path class="linha" d="M{esquerda:g} {topo:g}h{2 * celula_l:g}v{linhas * celula_a}'
            f'h{-2 * celula_l:g}zM{esquerda + celula_l:g} {topo:g}v{linhas * celula_a}'
            f'{divisorias}"/>')
        for i, (nome, grupo) in enumerate(STACKS):
            x, y = esquerda + i % 2 * celula_l, topo + i // 2 * celula_a
            self.corpo.append(
                f'<rect class="acende" style="animation-delay:{2 + i * .9:.1f}s" '
                f'x="{x:g}" y="{y:g}" width="{celula_l:g}" height="{celula_a}"/>')
            self.texto(x + 12, y + 22, nome, "nome")
            self.texto(x + celula_l - 12, y + 22, grupo, ancora="end")
        self.css.append(f"""
.acende{{fill:{self.cor['destaque']};opacity:0;animation:acender {len(STACKS) * .9:g}s ease-in-out infinite}}
@keyframes acender{{0%,16%,100%{{opacity:0}}6%{{opacity:.2}}}}""")
        return topo + linhas * celula_a + self.margem

    def malha_de_fundo(self, altura) -> str:
        """Malha fina que só aparece onde uma luz passa."""
        largura, g = self.largura, 20 if self.compacto else 21
        percurso = (f"M{largura * .1:g} {altura * .15:g}"
                    f"C{largura * .5:g} {-altura * .1:g} {largura * 1.1:g} {altura * .3:g} "
                    f"{largura * .85:g} {altura * .7:g}"
                    f"S{largura * .1:g} {altura:g} {largura * .1:g} {altura * .15:g}")
        self.defs.append(f"""<pattern id="malha" width="{g}" height="{g}" patternUnits="userSpaceOnUse">
<path d="M{g} 0H0V{g}" fill="none" stroke="{self.cor['destaque']}"/></pattern>
<radialGradient id="brilho"><stop stop-color="#fff" stop-opacity=".38"/>
<stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>
<mask id="luz" maskUnits="userSpaceOnUse" x="0" y="0" width="{largura}" height="{altura}">
<circle r="{190 if self.compacto else 240}" fill="url(#brilho)">
<animateMotion dur="18s" repeatCount="indefinite" path="{percurso}"/></circle></mask>""")
        return (f'<g class="malha" mask="url(#luz)">'
                f'<rect width="{largura}" height="{altura}" fill="url(#malha)"/></g>')

    # Montagem

    def descricao(self) -> str:
        """Versão em texto, para leitores de tela."""
        anos = ", ".join(f"{ano}: {numero(n)}" for ano, n in sorted(self.dados.anos.items()))
        numeros = ", ".join(f"{valor} {rotulo}" for valor, rotulo in metricas(self.dados))
        linguagens = ", ".join(f"{nome} {porcentagem(fracao)}"
                               for nome, fracao in ranking(self.dados.linguagens))
        return (f"Contribuições por ano: {anos}. {numeros}. "
                f"Linguagens: {linguagens or 'sem dados'}. "
                f"Stacks: {', '.join(nome for nome, _ in STACKS)}.")

    def svg(self) -> str:
        fim_topo = self.topo()
        fim_calendario = self.calendario(fim_topo)
        fim_linguagens = self.linguagens(fim_calendario)
        if self.compacto:
            inicio_stacks = fim_linguagens + 4
            self.linha(0, inicio_stacks, self.largura, inicio_stacks)
            altura = math.ceil(self.stacks(0, inicio_stacks))
        else:
            altura = math.ceil(max(fim_linguagens, self.stacks(self.coluna, fim_calendario)))
            self.linha(self.coluna, fim_calendario, self.coluna, altura)
            self.cruz(self.coluna, fim_calendario)
        malha = self.malha_de_fundo(altura)

        largura, quebra = self.largura, "\n"
        return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {largura} {altura}" width="{largura}" height="{altura}" role="img" aria-labelledby="titulo descricao">
<title id="titulo">Painel de atividade no GitHub</title>
<desc id="descricao">{escape(self.descricao())}</desc>
<style>
text{{font:12px {MONO};fill:{self.cor['suave']}}}
.nome{{font:13px {SANS};fill:{self.cor['texto']}}}
.linha{{fill:none;stroke:{self.cor['linha']}}}
.cruz{{fill:none;stroke:{self.cor['suave']}}}
.entra{{animation:entrar .7s cubic-bezier(.2,.7,.2,1) backwards}}
@keyframes entrar{{from{{opacity:0;transform:translateY(8px)}}}}{"".join(self.css)}
@media (prefers-reduced-motion:reduce){{*{{animation:none!important}}.malha,.cobra{{display:none}}}}
</style>
<defs>
<clipPath id="moldura"><rect width="{largura}" height="{altura}" rx="10"/></clipPath>
{quebra.join(self.defs)}
</defs>
<g clip-path="url(#moldura)">
<rect width="{largura}" height="{altura}" fill="{self.cor['fundo']}"/>
{malha}
{quebra.join(self.corpo)}
</g>
<rect class="linha" x=".5" y=".5" width="{largura - 1}" height="{altura - 1}" rx="9.5"/>
</svg>
"""


def direcao(a, b) -> int:
    """Ângulo, em graus, de quem anda de a até b em linha reta."""
    if a[0] == b[0]:
        return 90 if b[1] > a[1] else -90
    return 0 if b[0] > a[0] else 180


# ───────────── Execução ─────────────

def salvar(dados: Dados, pasta: Path):
    pasta.mkdir(parents=True, exist_ok=True)
    for tema in TEMAS:
        for sufixo, compacto in (("", False), ("-mobile", True)):
            arquivo = pasta / f"painel-{tema}{sufixo}.svg"
            arquivo.write_text(Painel(dados, tema, compacto).svg(), encoding="utf-8")
            print(f"gerado: {arquivo}")


def main():
    usuario = os.environ.get("USUARIO") or os.environ.get("GITHUB_REPOSITORY_OWNER")
    token_pessoal = os.environ.get("PAINEL_TOKEN")
    token = token_pessoal or os.environ.get("GITHUB_TOKEN")
    if not usuario or not token:
        sys.exit("Defina USUARIO e GITHUB_TOKEN (ou PAINEL_TOKEN).")
    try:
        dados = GitHub(usuario, token, inclui_privados=bool(token_pessoal)).coletar()
    except urllib.error.HTTPError as erro:
        dica = " O token pode ter expirado." if erro.code == 401 else ""
        sys.exit(f"A API do GitHub respondeu HTTP {erro.code}.{dica}")
    except (urllib.error.URLError, TimeoutError, RuntimeError) as erro:
        sys.exit(f"Não deu para buscar os dados no GitHub: {erro}")
    salvar(dados, Path(sys.argv[1] if len(sys.argv) > 1 else "dist"))


if __name__ == "__main__":
    main()
