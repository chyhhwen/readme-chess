"""把棋局畫成一張 SVG：花園裡的木棋盤，棋子是方塊貓。

背景和貓是事先用 chyhhwen.github.io 的 3D 花園拍好的圖（art/），這裡只負責排位置、
寫字、重播上一回合，所以在 Actions 裡不用跑 3D，也不用多裝套件。
座標：直行（a–h）是 u、橫排（1–8）是 v，格子 e4 就是 u 4–5、v 3–4。
"""

import base64
import html
import json
import math
from functools import lru_cache
from pathlib import Path

import chess

ART = Path(__file__).resolve().parent / "art"
W, H = 1200, 700
LOOP = 18.0  # 幾秒重播一次上一回合
BACK, FIRST, SECOND, HOP = 2.6, 3.4, 4.9, 0.72  # 退回去、訪客走、AI 走、跳多久

SEASONS = ("spring", "summer", "autumn", "winter")
SEASON_NAMES = {"spring": "春天", "summer": "夏天", "autumn": "秋天", "winter": "冬天"}
INK = {False: "#16202e", True: "#f6f1e6"}
YELLOW, YELLOW_DARK, RED = "#ffc928", "#c98d0a", "#d8452e"

# 貓的圖一格 112 × 120，(52, 88) 是腳踩的地方；上排是貓，下排是影子
CELL_W, CELL_H, FOOT_X, FOOT_Y = 112, 120, 52, 88
CELLS = [c + p for c in "wb" for p in "kqrbnp"]


def season_of(month):
    """3–5 月春、6–8 月夏、9–11 月秋、12–2 月冬（跟網站的 sky.js 一樣）"""
    return SEASONS[(month + 9) % 12 // 3]


# ---------------------------------------------------------------- 位置

def spot(u, v):
    """棋盤上的一點 → 圖上的 (x, y)。數字是照拍照的鏡頭算的，跟背景一起換"""
    w = 0.011803 * v + 1
    return ((66.868309 * u + 8.993861 * v + 494.526764) / w,
            (578.640394 - 49.821974 * v) / w)


def size_at(v):
    """這一排的貓要縮放多少（圖是照 e4 拍的）"""
    return (0.011803 * 3.5 + 1) / (0.011803 * v + 1)


def middle(square):
    return chess.square_file(square) + 0.5, chess.square_rank(square) + 0.5


def n(value):
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def at(t):
    return n(t / LOOP * 100) + "%"


# ---------------------------------------------------------------- 圖和字

@lru_cache
def picture(name):
    data = (ART / f"{name}.webp").read_bytes()
    return "data:image/webp;base64," + base64.b64encode(data).decode()


@lru_cache
def glyphs():
    return json.loads((ART / "glyphs.json").read_text(encoding="utf-8"))["glyphs"]


def text_width(text, k):
    return sum(glyphs().get(c, (13,))[0] for c in text) * k


def fit(text, k, width):
    """太長就切掉，補上 …"""
    if text_width(text, k) <= width:
        return text
    while text and text_width(text + "…", k) > width:
        text = text[:-1]
    return text + "…"


def write(text, x, y, k, extra=""):
    """像素字：k 是一個點多大，(x, y) 是基線的左邊"""
    out = []
    for char in text:
        if char in glyphs():
            advance, path = glyphs()[char]
            if path:
                out.append(f'<path transform="translate({n(x)} {n(y)})'
                           f' scale({n(k)})" d="{path}"/>')
        else:                                       # 字表裡沒有：用一般的字型
            advance = 13
            out.append(f'<text x="{n(x)}" y="{n(y)}" font-size="{12 * k}"'
                       f' font-family="sans-serif">{html.escape(char)}</text>')
        x += advance * k
    return f"<g {extra}>{''.join(out)}</g>" if extra else "".join(out)


def cell(key, row, dx=0):
    """從大圖裡剪一格出來。row 0 是貓、1 是影子"""
    i = CELLS.index(key)
    return (f'<svg x="{n(dx - FOOT_X)}" y="{-FOOT_Y}" width="{CELL_W}"'
            f' height="{CELL_H}" viewBox="{i * CELL_W} {row * CELL_H}'
            f' {CELL_W} {CELL_H}"><use href="#cats"/></svg>')


def round_of(board):
    """現在是第幾回合；下完了就是最後走到第幾回合"""
    if board.is_game_over(claim_draw=True):
        return (len(board.move_stack) + 1) // 2
    return board.fullmove_number


def key_of(piece):
    return ("w" if piece.color else "b") + chess.piece_symbol(piece.piece_type)


def stand(square, inner, extra=""):
    """把東西放在某一格上，大小跟著那一排"""
    u, v = middle(square)
    x, y = spot(u, v)
    return (f'<g transform="translate({n(x)} {n(y)}) scale({n(size_at(v))})"'
            f"{extra}>{inner}</g>")


def tile(square, color, opacity):
    u, v = chess.square_file(square), chess.square_rank(square)
    points = " ".join(f"{n(x)},{n(y)}" for x, y in
                      (spot(u, v), spot(u + 1, v), spot(u + 1, v + 1),
                       spot(u, v + 1)))
    return f'<polygon points="{points}" fill="{color}" opacity="{opacity}"/>'


# ---------------------------------------------------------------- 重播上一回合

def last_round(board):
    """最後一回合裡動過的棋子：[{keys, squares}]，各是「走之前、訪客走完、AI 走完」三個時間點。

    squares 裡的 None 是已經被吃掉；keys 會變是因為升變。
    """
    plies = min(2, len(board.move_stack))
    # 訪客一步就將死的時候，AI 沒有回棋，最後一手是白棋
    if plies == 2 and board.move_stack and board.turn == chess.BLACK:
        plies = 1
    now = board.copy()
    moves = [now.pop() for _ in range(plies)][::-1]
    actors = {sq: {"keys": [key_of(p)], "squares": [sq]}
              for sq, p in now.piece_map().items()}
    for move in moves:
        taken = None
        if now.is_en_passant(move):
            taken = chess.square(chess.square_file(move.to_square),
                                 chess.square_rank(move.from_square))
        elif now.is_capture(move):
            taken = move.to_square
        shifts = {move.from_square: move.to_square}
        if now.is_castling(move):
            rank = chess.square_rank(move.from_square)
            short = now.is_kingside_castling(move)
            shifts[chess.square(7 if short else 0, rank)] = chess.square(
                5 if short else 3, rank)
        now.push(move)
        after = {}
        for sq, actor in actors.items():
            if isinstance(sq, tuple):               # 早就被吃掉的
                actor["squares"].append(None)
                actor["keys"].append(actor["keys"][-1])
                after[sq] = actor
                continue
            new = None if sq == taken else shifts.get(sq, sq)
            actor["squares"].append(new)
            actor["keys"].append(key_of(now.piece_at(new)) if new is not None
                                 else actor["keys"][-1])
            after[new if new is not None else ("gone", id(actor))] = actor
        actors = after
    changed = [a for a in actors.values()
               if len(set(a["squares"])) > 1 or len(set(a["keys"])) > 1]
    return changed, moves


def replay(changed, moves):
    """回傳 (css, 疊在上面會動的貓, 本來那隻要先藏起來的格子)"""
    if not moves:
        return "", "", {}
    starts = [FIRST, SECOND][:len(moves)]
    css, top, hide = [], [], {}
    for i, actor in enumerate(sorted(
            changed, key=lambda a: -max(s // 8 for s in a["squares"]
                                        if s is not None))):
        squares, keys = actor["squares"], actor["keys"]
        life = [k for k, sq in enumerate(squares) if sq is not None]
        home = squares[life[-1]]                    # 畫在最後待過的那一格
        hu, hv = middle(home)
        hx, hy = spot(hu, hv)
        hk = size_at(hv)

        def place(u, v, lift=0.0):
            x, y = spot(u, v)
            return (f"translate({n((x - hx) / hk)}px,{n((y - hy) / hk - lift)}px)"
                    f" scale({n(size_at(v) / hk)})")

        ground, body = [], []
        u, v = middle(squares[0])
        ground.append((BACK, place(u, v)))
        body.append((BACK, place(u, v)))
        end = BACK
        for k, start in enumerate(starts):
            a, b = squares[k], squares[k + 1]
            if a is None:
                break
            if b is None:                           # 被吃掉：對方落地的時候消失
                end = start + HOP
                break
            if a != b:
                (au, av), (bu, bv) = middle(a), middle(b)
                far = math.hypot(bu - au, bv - av)
                steps = 9
                for s in range(1, steps + 1):
                    q = s / steps
                    where = (au + (bu - au) * q, av + (bv - av) * q)
                    t = start + HOP * (s - 1) / (steps - 1)
                    lift = (26 + 7 * far) * math.sin(math.pi * q)
                    ground.append((t, place(*where)))
                    body.append((t, place(*where, lift)))
                end = start + HOP
        # 還沒升變之前是兵
        change = next((k for k in range(1, len(keys)) if keys[k] != keys[k - 1]),
                      None)
        shown = keys[0] if change else keys[-1]
        for part, frames in (("g", ground), ("b", body)):
            rules = f"0%{{opacity:0;transform:{frames[0][1]}}}" + "".join(
                f"{at(t)}{{opacity:1;transform:{move}}}" for t, move in frames)
            css.append(f"@keyframes {part}{i}{{{rules}{at(end)}{{opacity:0}}"
                       "to{opacity:0}}")
            css.append(f".{part}{i}{{animation:{part}{i} {n(LOOP)}s step-end"
                       " infinite}")
        top.append(stand(home, f'<g class="fly g{i}">{cell(shown, 1)}</g>'
                               f'<g class="fly b{i}">{cell(shown, 0)}</g>'))
        if squares[-1] is not None:
            hide[squares[-1]] = end
        else:                                       # 碎成小方塊
            color = "#f6efe0" if shown[0] == "w" else "#504f66"
            bits = "".join(
                f'<rect x="{x}" y="{y}" width="{s}" height="{s}" fill="{c}"'
                f' style="--x:{dx}px;--y:{dy}px"/>'
                for x, y, s, dx, dy, c in (
                    (-14, -34, 9, -34, -30, color), (6, -36, 8, 30, -36, color),
                    (-4, -46, 7, -6, -52, color), (-18, -16, 8, -44, 2, color),
                    (12, -18, 9, 42, -4, color), (-2, -22, 8, 8, 16, color),
                    (2, -30, 6, 18, -58, YELLOW), (-10, -26, 6, -22, -50, YELLOW)))
            top.append(stand(home, f'<g class="bits" style="animation-delay:'
                                   f'{n(end - LOOP)}s">{bits}</g>'))
    for square, end in hide.items():
        css.append(f"@keyframes h{square}{{0%{{opacity:1}}{at(BACK)}{{opacity:0}}"
                   f"{at(end)}{{opacity:1}}}}.h{square}{{animation:h{square}"
                   f" {n(LOOP)}s step-end infinite}}")
    return "".join(css), "".join(top), hide


# ---------------------------------------------------------------- 整張圖

def notch(x, y, w, h, p):
    return (f"M{x} {y + p}h{p}v-{p}h{w - 2 * p}v{p}h{p}v{h - 2 * p}h-{p}v{p}"
            f"h-{w - 2 * p}v-{p}h-{p}z")


def panel(board, last, record, headline, button, ink):
    """左邊天空上的字"""
    x = 48
    out = [write(f"第 {round_of(board)} 回合", x, 92, 2),
           write(headline, x - 3, 158, 4)]
    y = 226
    if last:
        out.append(write("上一步", x, y, 2, 'opacity=".72"'))
        rows = [("wp", last["user"], last["white"])]
        if last.get("black"):
            rows.append(("bp", "AI", last["black"]))
        for key, who, san in rows:
            y += 56
            out.append(f'<path d="{notch(x, y - 30, 42, 42, 4)}" fill="#fff"'
                       f' opacity="{".2" if ink == INK[True] else ".45"}"/>'
                       f'<g transform="translate({x + 20} {y + 5}) scale(.72)">'
                       f"{cell(key, 0)}</g>")
            out.append(write(fit(who, 2, 158), x + 58, y, 2))
            out.append(write(san, x + 226, y, 2))
    else:
        for line in ("新的一局，", "第一步給你走。"):
            out.append(write(line, x, y, 2))
            y += 36
    out.append(f'<path d="{notch(x, 372, 188, 60, 5)}" fill="{YELLOW_DARK}"/>'
               f'<path d="{notch(x, 372, 188, 55, 5)}" fill="{YELLOW}"/>')
    label = text_width(button, 3)
    out.append(write(button, x + (188 - label) / 2, 411, 3,
                     'fill="#16202e"'))
    score = (("訪客", record["white"]), ("AI", record["black"]),
             ("和棋", record["draw"]))
    at_x = x
    for name, value in score:
        out.append(write(name, at_x, 490, 2, 'opacity=".72"'))
        out.append(write(str(value), at_x, 528, 3))
        at_x += max(96, text_width(str(value), 3) + 24)
    return f'<g fill="{ink}">{"".join(out)}</g>'


def drifting(season, night):
    """春天花瓣、夏夜螢火蟲、秋天落葉、冬天雪"""
    if season == "summer":
        if not night:
            return "", ""
        dots = "".join(
            f'<rect x="{360 + i * 173 % 780}" y="{60 + i * 97 % 560}" width="5"'
            f' height="5" style="animation-delay:-{n(i * 0.7 % 3)}s"/>'
            for i in range(12))
        return (".air rect{animation:air 3s step-end infinite}@keyframes air{"
                "0%{opacity:0}30%{opacity:1}45%{opacity:.6;transform:"
                "translate(5px,-5px)}70%{opacity:0}}",
                f'<g class="air" fill="#f7ff9a">{dots}</g>')
    colors, count, across = {
        "spring": (("#ffc2d6", "#ff9dbd", "#ffd9e6"), 16, 200),
        "autumn": (("#e8572c", "#f5bd3d", "#d8452e"), 14, 220),
        "winter": (("#ffffff", "#ffffff", "#dfe8ff"), 30, 90)}[season]
    dots = "".join(
        f'<rect x="{(i * 397) % 1240 - 60}" y="-10" width="{5 + i % 3}"'
        f' height="{5 + i % 3}" fill="{colors[i % 3]}" style="animation-duration:'
        f'{n(8 + i * 1.7 % 5)}s;animation-delay:-{n(i * 2.3 % 12)}s"/>'
        for i in range(count))
    return (".air rect{animation:air 9s steps(72) infinite}@keyframes air{to{"
            f"transform:translate({across}px,{H + 20}px)}}}}",
            f'<g class="air">{dots}</g>')


def draw(board, last, record, headline, button, season, night):
    """整張棋盤的 SVG。night：深色主題看到的那張（同一盤棋，天黑了）"""
    when = "night" if night else "day"
    ink = INK[night]
    changed, moves = last_round(board)
    css, flying, hide = replay(changed, moves)
    air_css, air = drifting(season, night)

    tiles = "".join(tile(sq, YELLOW, 0.5) for sq in
                    ((moves[-1].from_square, moves[-1].to_square)
                     if moves else ()))
    alarm = ""
    if board.is_check():
        king = board.king(board.turn)
        tiles += tile(king, RED, 0.72)
        alarm = stand(king, f'<g class="alarm"><path d="{notch(-11, -102, 22, 36, 4)}"'
                            f' fill="#fffaf0"/><path fill="{RED}" d="M-3-95h6v14h-6z'
                            'M-3-77h6v5h-6z"/></g>')

    cats = []
    for rank in range(7, -1, -1):                   # 後排先畫，前排蓋在上面
        for shadow in (1, 0):
            for file in range(8):
                square = chess.square(file, rank)
                piece = board.piece_at(square)
                if piece:
                    cls = f' class="h{square}"' if square in hide else ""
                    cats.append(stand(square, cell(key_of(piece), shadow), cls))

    names = []
    for i in range(8):
        fx, fy = spot(i + 0.5, -0.32)
        names.append(write("abcdefgh"[i], fx - 6, fy + 5, 2))
        rx, ry = spot(-0.24, i + 0.5)
        names.append(write(str(i + 1), rx - 6, ry + 8, 2))
    label = "".join(names)
    # 冬天的邊框積了雪，字要換成深色
    chalk, edge = (("#3a2618", "#ffffff") if season == "winter"
                   else ("#fff3dc", "#3a2618"))

    lamps = ""
    if night:                                       # 四個角的燈籠照在貓身上
        lamps = '<g class="lamp">' + "".join(
            f'<circle cx="{n(x)}" cy="{n(y)}" r="{r}" fill="url(#glow)"/>'
            for x, y, r in ((468, 562, 150), (1062, 562, 150), (494, 124, 96),
                            (1034, 124, 96))) + "</g>"

    about = [f"花園裡的貓棋盤，{SEASON_NAMES[season]}的{'晚上' if night else '白天'}。",
             f"第 {round_of(board)} 回合，{headline}。"]
    if last:
        about.append(f"上一步：{last['user']} 走 {last['white']}" + (
            f"，AI 回 {last['black']}" if last.get("black") else "") + "。")

    style = (
        ".fly{opacity:0}.bits rect{opacity:0;animation:bits "
        f"{n(LOOP)}s step-end infinite;animation-delay:inherit}}"
        "@keyframes bits{0%{opacity:1;transform:translate(0,0)}"
        "1%{opacity:1;transform:translate(calc(var(--x)*.45),calc(var(--y)*.6))}"
        "2%{opacity:1;transform:translate(calc(var(--x)*.8),calc(var(--y)*.95))}"
        "3%{opacity:.7;transform:translate(var(--x),var(--y))}4%{opacity:0}"
        "to{opacity:0}}"
        ".alarm{animation:alarm 1.2s step-end infinite}@keyframes alarm{"
        "50%{transform:translateY(-5px)}}"
        ".lamp{animation:lamp 3.5s step-end infinite}@keyframes lamp{0%{opacity:1}"
        "18%{opacity:.84}30%{opacity:.95}55%{opacity:.8}70%{opacity:1}"
        "86%{opacity:.9}}"
        f"{air_css}{css}"
        "@media (prefers-reduced-motion:reduce){*{animation:none!important}}")

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}"'
        f' width="{W}" height="{H}" role="img" aria-labelledby="t">'
        f'<title id="t">{html.escape("".join(about))}</title>'
        "<!-- 貓的美術授權跟程式不同，見 chess/art/LICENSE.md。Required Notice:"
        " Copyright chyhhwen (https://github.com/chyhhwen) -->"
        f"<style>{style}</style><defs>"
        f'<image id="cats" href="{picture("cats-" + when)}" width="1344"'
        ' height="240"/>'
        '<radialGradient id="glow"><stop stop-color="#ffb45e" stop-opacity=".5"/>'
        '<stop offset=".5" stop-color="#ff9a48" stop-opacity=".16"/>'
        '<stop offset="1" stop-color="#ff9a48" stop-opacity="0"/></radialGradient>'
        f'<clipPath id="card"><path d="{notch(0, 0, W, H, 8)}"/></clipPath>'
        '</defs><g clip-path="url(#card)">'
        f'<image href="{picture(f"board-{season}-{when}")}" width="{W}"'
        f' height="{H}"/>{tiles}'
        f'<g fill="none" stroke="{edge}" stroke-width="1.2" opacity=".8">{label}</g>'
        f'<g fill="{chalk}">{label}</g>'
        f'{"".join(cats)}{flying}{alarm}{lamps}{air}'
        f"{panel(board, last, record, headline, button, ink)}</g></svg>\n")
