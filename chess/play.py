"""README chess: a visitor plays White, a small engine replies as Black.

Triggered by GitHub Actions when an issue titled "chess|..." is opened.
Inputs come from environment variables (never interpolated into a shell):
  ISSUE_TITLE   e.g. "chess|move|e2e4", "chess|new", "chess|render"
  ISSUE_USER    GitHub login of the issue author
  REPO          "owner/repo" of this chess repo (not the profile repo)

Writes README.md, board.svg and board-night.svg in this repo only. The
profile repo just embeds the two pictures, so no token ever needs write
access to it.
  COMMENT_FILE  where to write the reply posted on the issue
"""

import html
import json
import os
import random
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import chess

import catboard

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "chess" / "state.json"
README = ROOT / "README.md"
# Embedded by the profile README, so they must stay at these paths.
BOARD_SVG = ROOT / "board.svg"  # light theme: daytime
BOARD_NIGHT_SVG = ROOT / "board-night.svg"  # dark theme: same game, at night
TAIWAN = timezone(timedelta(hours=8))
START = "<!-- CHESS:START -->"
END = "<!-- CHESS:END -->"

THINK_SECONDS = 6.0
MATE = 100_000
VALUES = {
    chess.PAWN: 100,
    chess.KNIGHT: 320,
    chess.BISHOP: 330,
    chess.ROOK: 500,
    chess.QUEEN: 900,
    chess.KING: 0,
}
# In the order the move table lists them.
PIECES = (
    (chess.PAWN, "p", "士兵"),
    (chess.KNIGHT, "n", "騎士"),
    (chess.BISHOP, "b", "主教"),
    (chess.ROOK, "r", "城堡"),
    (chess.QUEEN, "q", "皇后"),
    (chess.KING, "k", "國王"),
)


# ---------------------------------------------------------------- state

def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {
        "moves": [],
        "last": None,
        "record": {"white": 0, "black": 0, "draw": 0},
    }


def save_state(state):
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def board_from(state):
    # Replay the whole game so threefold repetition can be detected.
    board = chess.Board()
    for uci in state["moves"]:
        board.push_uci(uci)
    return board


def record_result(state, board):
    outcome = board.outcome(claim_draw=True)
    if outcome is None:
        return None
    if outcome.winner is chess.WHITE:
        state["record"]["white"] += 1
    elif outcome.winner is chess.BLACK:
        state["record"]["black"] += 1
    else:
        state["record"]["draw"] += 1
    return outcome


# ---------------------------------------------------------------- engine

# Piece-square tables (Simplified Evaluation Function). Written as seen by
# White: first row is rank 8, last row is rank 1, columns a..h.
PST = {
    chess.PAWN: [
         0,   0,   0,   0,   0,   0,   0,   0,
        50,  50,  50,  50,  50,  50,  50,  50,
        10,  10,  20,  30,  30,  20,  10,  10,
         5,   5,  10,  25,  25,  10,   5,   5,
         0,   0,   0,  20,  20,   0,   0,   0,
         5,  -5, -10,   0,   0, -10,  -5,   5,
         5,  10,  10, -20, -20,  10,  10,   5,
         0,   0,   0,   0,   0,   0,   0,   0,
    ],
    chess.KNIGHT: [
        -50, -40, -30, -30, -30, -30, -40, -50,
        -40, -20,   0,   0,   0,   0, -20, -40,
        -30,   0,  10,  15,  15,  10,   0, -30,
        -30,   5,  15,  20,  20,  15,   5, -30,
        -30,   0,  15,  20,  20,  15,   0, -30,
        -30,   5,  10,  15,  15,  10,   5, -30,
        -40, -20,   0,   5,   5,   0, -20, -40,
        -50, -40, -30, -30, -30, -30, -40, -50,
    ],
    chess.BISHOP: [
        -20, -10, -10, -10, -10, -10, -10, -20,
        -10,   0,   0,   0,   0,   0,   0, -10,
        -10,   0,   5,  10,  10,   5,   0, -10,
        -10,   5,   5,  10,  10,   5,   5, -10,
        -10,   0,  10,  10,  10,  10,   0, -10,
        -10,  10,  10,  10,  10,  10,  10, -10,
        -10,   5,   0,   0,   0,   0,   5, -10,
        -20, -10, -10, -10, -10, -10, -10, -20,
    ],
    chess.ROOK: [
          0,   0,   0,   0,   0,   0,   0,   0,
          5,  10,  10,  10,  10,  10,  10,   5,
         -5,   0,   0,   0,   0,   0,   0,  -5,
         -5,   0,   0,   0,   0,   0,   0,  -5,
         -5,   0,   0,   0,   0,   0,   0,  -5,
         -5,   0,   0,   0,   0,   0,   0,  -5,
         -5,   0,   0,   0,   0,   0,   0,  -5,
          0,   0,   0,   5,   5,   0,   0,   0,
    ],
    chess.QUEEN: [
        -20, -10, -10,  -5,  -5, -10, -10, -20,
        -10,   0,   0,   0,   0,   0,   0, -10,
        -10,   0,   5,   5,   5,   5,   0, -10,
         -5,   0,   5,   5,   5,   5,   0,  -5,
          0,   0,   5,   5,   5,   5,   0,  -5,
        -10,   5,   5,   5,   5,   5,   0, -10,
        -10,   0,   5,   0,   0,   0,   0, -10,
        -20, -10, -10,  -5,  -5, -10, -10, -20,
    ],
    chess.KING: [  # middlegame: stay castled
        -30, -40, -40, -50, -50, -40, -40, -30,
        -30, -40, -40, -50, -50, -40, -40, -30,
        -30, -40, -40, -50, -50, -40, -40, -30,
        -30, -40, -40, -50, -50, -40, -40, -30,
        -20, -30, -30, -40, -40, -30, -30, -20,
        -10, -20, -20, -20, -20, -20, -20, -10,
         20,  20,   0,   0,   0,   0,  20,  20,
         20,  30,  10,   0,   0,  10,  30,  20,
    ],
}
KING_ENDGAME = [  # endgame: walk to the centre
    -50, -40, -30, -20, -20, -30, -40, -50,
    -30, -20, -10,   0,   0, -10, -20, -30,
    -30, -10,  20,  30,  30,  20, -10, -30,
    -30, -10,  30,  40,  40,  30, -10, -30,
    -30, -10,  30,  40,  40,  30, -10, -30,
    -30, -10,  20,  30,  30,  20, -10, -30,
    -30, -30,   0,   0,   0,   0, -30, -30,
    -50, -30, -30, -30, -30, -30, -30, -50,
]
ENDGAME_MATERIAL = 1300  # non-pawn, non-king material of both sides


def pst_value(piece_type, color, square, endgame=False):
    file, rank = square % 8, square // 8
    # Tables are drawn from White's side; mirror the rank for Black.
    row = 7 - rank if color == chess.WHITE else rank
    table = KING_ENDGAME if (endgame and piece_type == chess.KING) \
        else PST[piece_type]
    return table[row * 8 + file]


def evaluate(board):
    """Score from the side to move's point of view."""
    pieces = board.piece_map().items()
    heavy = sum(VALUES[p.piece_type] for _, p in pieces
                if p.piece_type not in (chess.PAWN, chess.KING))
    endgame = heavy <= ENDGAME_MATERIAL
    score = 0
    for square, piece in pieces:
        value = VALUES[piece.piece_type] + pst_value(
            piece.piece_type, piece.color, square, endgame)
        score += value if piece.color == board.turn else -value
    return score


def ordered(board, moves):
    def key(move):
        if board.is_capture(move):
            victim = board.piece_type_at(move.to_square) or chess.PAWN
            attacker = board.piece_type_at(move.from_square)
            return -(10 * VALUES[victim] - VALUES[attacker])
        return 0 if move.promotion else 1

    return sorted(moves, key=key)


class OutOfTime(Exception):
    pass


class Engine:
    def __init__(self, seconds):
        self.deadline = time.monotonic() + seconds
        self.nodes = 0

    def tick(self):
        self.nodes += 1
        if self.nodes % 512 == 0 and time.monotonic() > self.deadline:
            raise OutOfTime

    def quiesce(self, board, alpha, beta, depth=0):
        self.tick()
        stand = evaluate(board)
        if stand >= beta:
            return beta
        alpha = max(alpha, stand)
        if depth >= 4:
            return alpha
        captures = [m for m in board.legal_moves if board.is_capture(m)]
        for move in ordered(board, captures):
            board.push(move)
            score = -self.quiesce(board, -beta, -alpha, depth + 1)
            board.pop()
            if score >= beta:
                return beta
            alpha = max(alpha, score)
        return alpha

    def negamax(self, board, depth, alpha, beta, ply):
        self.tick()
        moves = list(board.legal_moves)
        if not moves:
            return -MATE + ply if board.is_check() else 0
        if board.is_insufficient_material() or board.halfmove_clock >= 100:
            return 0
        if depth == 0:
            return self.quiesce(board, alpha, beta)
        for move in ordered(board, moves):
            board.push(move)
            score = -self.negamax(board, depth - 1, -beta, -alpha, ply + 1)
            board.pop()
            if score >= beta:
                return beta
            alpha = max(alpha, score)
        return alpha

    def best_move(self, board):
        moves = list(board.legal_moves)
        random.shuffle(moves)  # vary play between equal moves
        best = moves[0]
        depth = 1
        while True:
            try:
                scored = []
                for move in ordered(board, moves):
                    board.push(move)
                    score = -self.negamax(board, depth - 1, -MATE, MATE, 1)
                    board.pop()
                    scored.append((score, move))
            except OutOfTime:
                # Unwind any moves pushed by the interrupted search.
                while len(board.move_stack) > self.root_len:
                    board.pop()
                break
            top = max(s for s, _ in scored)
            best = random.choice([m for s, m in scored if s == top])
            # Search the best move first next time.
            moves = [best] + [m for m in moves if m != best]
            if top >= MATE - 100 or depth >= 6:
                break
            depth += 1
        return best

    def play(self, board):
        self.root_len = len(board.move_stack)
        return self.best_move(board)


# ---------------------------------------------------------------- render

def issue_link(repo, title):
    body = "直接送出就好，不用改任何內容。"
    query = urllib.parse.urlencode({"title": title, "body": body})
    return f"https://github.com/{repo}/issues/new?{query}"


def headline(board, outcome):
    """The big words on the picture."""
    if outcome is None:
        return "白貓被將軍！" if board.is_check() else "輪到白貓"
    if outcome.winner is None:
        return "和棋"
    return "白貓贏了！" if outcome.winner is chess.WHITE else "黑貓贏了！"


def write_boards(state, board):
    outcome = board.outcome(claim_draw=True)
    season = catboard.season_of(datetime.now(TAIWAN).month)
    for path, night in ((BOARD_SVG, False), (BOARD_NIGHT_SVG, True)):
        svg = catboard.draw(
            board, state.get("last"), state["record"],
            headline(board, outcome), "開新局" if outcome else "選一步",
            season, night)
        path.write_text(svg, encoding="utf-8")


def render_moves(board, repo):
    groups = {}
    for move in board.legal_moves:
        groups.setdefault(move.from_square, []).append(move)
    rows = []
    for kind, icon, name in PIECES:
        squares = sorted((s for s in groups
                          if board.piece_type_at(s) == kind),
                         key=lambda s: (chess.square_file(s),
                                        chess.square_rank(s)))
        if not squares:
            continue
        cells = []
        for square in squares:
            links = " ".join(
                f'<a href="{html.escape(issue_link(repo, f"chess|move|{m.uci()}"))}">'
                f"<code>{board.san(m)}</code></a>"
                for m in sorted(groups[square], key=lambda m: m.uci()))
            cells.append(f"<b>{chess.square_name(square)}</b>&nbsp;&nbsp;{links}")
        # Pawns have few moves each: let them share lines.
        joined = ("&emsp; " if kind == chess.PAWN else "<br>").join(cells)
        rows.append(f'<tr><td nowrap width="112"><img src="chess/art/{icon}.svg" width="42"'
                    f' align="absmiddle" alt="">&nbsp; {name}</td>'
                    f"<td>{joined}</td></tr>")
    return "<table>\n" + "\n".join(rows) + "\n</table>"


def user_link(login):
    return f"[{login}](https://github.com/{login})"


def describe_outcome(outcome):
    if outcome.winner is chess.WHITE:
        return "🎉 白貓（訪客）獲勝！"
    if outcome.winner is chess.BLACK:
        return "🤖 黑貓（AI）獲勝！"
    reasons = {
        chess.Termination.STALEMATE: "逼和",
        chess.Termination.INSUFFICIENT_MATERIAL: "子力不足",
        chess.Termination.FIFTY_MOVES: "五十步規則",
        chess.Termination.SEVENTYFIVE_MOVES: "七十五步規則",
        chess.Termination.THREEFOLD_REPETITION: "三次重複局面",
        chess.Termination.FIVEFOLD_REPETITION: "五次重複局面",
    }
    return f"🤝 和棋（{reasons.get(outcome.termination, '和局')}）"


def render(state, repo):
    board = board_from(state)
    outcome = board.outcome(claim_draw=True)
    last = state.get("last")
    r = state["record"]

    # A new URL every move, so neither GitHub's image cache nor the
    # browser can serve the previous board.
    games = r["white"] + r["black"] + r["draw"]
    branch = os.environ.get("GITHUB_REF_NAME") or "main"
    base = f"https://raw.githubusercontent.com/{repo}/{branch}"
    version = f"?v={games}-{len(state['moves'])}"
    new_game = issue_link(repo, "chess|new")
    target = html.escape(new_game) if outcome else "#選一步"
    alt = f"第 {catboard.round_of(board)} 回合，{headline(board, outcome)}"
    out = [
        '<p align="center">',
        f'  <a href="{target}">',
        "    <picture>",
        '      <source media="(prefers-color-scheme: dark)"'
        f' srcset="{base}/board-night.svg{version}">',
        f'      <img src="{base}/board.svg{version}" width="100%"'
        f' alt="花園裡的貓棋盤：{alt}">',
        "    </picture>",
        "  </a>",
        "</p>",
        "",
    ]

    if outcome:
        out += [f"## {describe_outcome(outcome)}", "",
                f"**[開新的一局]({new_game})**", ""]
    else:
        out += ["## 選一步", "",
                "點一個走法，會幫你開好一個 Issue，直接送出就好。"
                "大約一分鐘後黑貓會回一步，重新整理就看得到。", "",
                render_moves(board, repo), "",
                "<sub>字母是棋子：N 騎士、B 主教、R 城堡、Q 皇后、K 國王，士兵不寫；"
                "後面是走到哪一格。x 吃掉、+ 將軍、# 將死、O-O 入堡、"
                "=Q 是士兵走到底變皇后。</sub>", ""]

    story = ""
    if last:
        story = f"上一步是 {user_link(last['user'])} 走的 `{last['white']}`"
        if last.get("black"):
            story += f"，黑貓回了 `{last['black']}`"
        story += "。"
    out.append(f"{story}到目前為止：訪客 {r['white']} 勝、"
               f"黑貓 {r['black']} 勝、和棋 {r['draw']}。")
    return "\n".join(out)


def write_readme(block):
    text = README.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    if not pattern.search(text):
        raise SystemExit(f"README.md 裡找不到 {START} ... {END}")
    new = pattern.sub(lambda _: f"{START}\n{block}\n{END}", text, count=1)
    README.write_text(new, encoding="utf-8")


# ---------------------------------------------------------------- main

def handle(title, user, state):
    """Apply the request to state. Returns the reply for the issue."""
    parts = title.strip().split("|")
    action = parts[1] if len(parts) > 1 else ""
    board = board_from(state)

    if action == "render":
        return "已重新產生棋盤。"

    if action == "new":
        if board.outcome(claim_draw=True) is None and state["moves"]:
            return "目前這局還沒下完，等分出勝負後才能開新局喔。"
        state["moves"] = []
        state["last"] = None
        return "已經開了新的一局，你是白貓，先走！"

    if action != "move" or len(parts) < 3:
        return "看不懂這個指令，請從 README 上的連結下棋。"

    uci = parts[2].strip().lower()
    if not re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", uci):
        # Never echo unvalidated input back into a public comment.
        return "走法格式不正確，請從 README 上的連結下棋。"
    if board.outcome(claim_draw=True) is not None:
        return "這局已經結束了，請按 README 上的「開新的一局」。"

    move = chess.Move.from_uci(uci)
    if move not in board.legal_moves:
        return (f"`{uci}` 現在不是合法走法，可能有人搶先下了。"
                "請重新整理頁面再選一次。")

    white_san = board.san(move)
    board.push(move)
    state["moves"].append(uci)
    state["last"] = {"user": user, "white": white_san, "black": None}

    outcome = record_result(state, board)
    if outcome:
        return f"你走了 `{white_san}`。{describe_outcome(outcome)}"

    reply = Engine(THINK_SECONDS).play(board)
    black_san = board.san(reply)
    board.push(reply)
    state["moves"].append(reply.uci())
    state["last"]["black"] = black_san

    msg = f"你走了 `{white_san}`，AI 回了 `{black_san}`。"
    outcome = record_result(state, board)
    if outcome:
        msg += describe_outcome(outcome)
    return msg


def main():
    title = os.environ.get("ISSUE_TITLE", "chess|render")
    user = os.environ.get("ISSUE_USER") or ""
    # GitHub logins are [A-Za-z0-9-]; anything else is not trusted.
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", user):
        user = "someone"
    repo = os.environ["REPO"]
    comment_file = os.environ.get("COMMENT_FILE")

    state = load_state()
    message = handle(title, user, state)
    save_state(state)
    write_boards(state, board_from(state))
    write_readme(render(state, repo))

    message += f"\n\n[回到棋盤](https://github.com/{repo})"
    if comment_file:
        Path(comment_file).write_text(message, encoding="utf-8")
    print(message)


if __name__ == "__main__":
    main()
