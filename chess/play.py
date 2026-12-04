"""README chess: a visitor plays White, a small engine replies as Black.

Triggered by GitHub Actions when an issue titled "chess|..." is opened.
Inputs come from environment variables (never interpolated into a shell):
  ISSUE_TITLE   e.g. "chess|move|e2e4", "chess|new", "chess|render"
  ISSUE_USER    GitHub login of the issue author
  REPO          "owner/repo" of this chess repo (not the profile repo)

Writes README.md and board.svg in this repo only. The profile repo just
embeds board.svg, so no token ever needs write access to it.
  COMMENT_FILE  where to write the reply posted on the issue
"""

import json
import os
import random
import re
import time
import urllib.parse
from pathlib import Path

import chess
import chess.svg

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "chess" / "state.json"
README = ROOT / "README.md"
# Embedded by the profile README, so it must stay at this path.
BOARD_SVG = ROOT / "board.svg"
GRUVBOX = {
    "square light": "#ebdbb2",
    "square dark": "#a89984",
    "square light lastmove": "#fabd2f",
    "square dark lastmove": "#d79921",
    "margin": "#282828",
    "coord": "#ebdbb2",
    "inner border": "#282828",
    "outer border": "#282828",
}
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
# Text variation selector: stops ♟ etc. from rendering as colour emoji.
VS15 = "︎"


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

def centrality(square):
    file, rank = chess.square_file(square), chess.square_rank(square)
    return -(abs(3.5 - file) + abs(3.5 - rank))  # 0 is best, -7 worst


def evaluate(board):
    """Score from the side to move's point of view."""
    score = 0
    for square, piece in board.piece_map().items():
        value = VALUES[piece.piece_type]
        if piece.piece_type in (chess.KNIGHT, chess.BISHOP, chess.PAWN):
            value += int(4 * centrality(square)) + 14
        if piece.piece_type == chess.PAWN:
            rank = chess.square_rank(square)
            value += 6 * (rank if piece.color == chess.WHITE else 7 - rank)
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
    body = "直接按下 **Submit new issue** 就好，不用修改任何內容。"
    query = urllib.parse.urlencode({"title": title, "body": body})
    return f"https://github.com/{repo}/issues/new?{query}"


def piece_char(piece):
    return piece.unicode_symbol() + VS15 if piece else " "


def write_svg(board):
    svg = chess.svg.board(
        board,
        lastmove=board.move_stack[-1] if board.move_stack else None,
        check=board.king(board.turn) if board.is_check() else None,
        size=400,
        coordinates=True,
        colors=GRUVBOX,
    )
    BOARD_SVG.write_text(svg, encoding="utf-8")


def render_moves(board, repo):
    groups = {}
    for move in board.legal_moves:
        groups.setdefault(move.from_square, []).append(move)
    lines = []
    for square in sorted(groups, key=lambda s: (chess.square_file(s),
                                                 chess.square_rank(s))):
        piece = piece_char(board.piece_at(square))
        links = []
        for move in sorted(groups[square], key=lambda m: m.uci()):
            label = board.san(move)
            url = issue_link(repo, f"chess|move|{move.uci()}")
            links.append(f"[{label}]({url})")
        name = chess.square_name(square)
        lines.append(f"- {piece} **{name}** → " + " · ".join(links))
    return "\n".join(lines)


def user_link(login):
    return f"[{login}](https://github.com/{login})"


def describe_outcome(outcome):
    if outcome.winner is chess.WHITE:
        return "🎉 白棋（訪客）獲勝！"
    if outcome.winner is chess.BLACK:
        return "🤖 黑棋（AI）獲勝！"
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
    last = state.get("last")
    owner = repo.split("/")[0]

    out = ["你執**白棋**，點下面的走法會開一個 Issue，"
           "送出後約一分鐘 AI 會回一步黑棋，重新整理就看得到。", ""]
    out.append(f"<sub>← 回到 [{owner} 的個人頁]"
               f"(https://github.com/{owner})</sub>")
    out.append("")

    if last:
        out.append(f"上一回合：{user_link(last['user'])} 走 "
                   f"`{last['white']}`"
                   + (f"，AI 回 `{last['black']}`" if last.get("black")
                      else ""))
        out.append("")

    out.append('<p align="center">'
               '<img src="board.svg" width="400" alt="棋盤" /></p>')
    out.append("")

    outcome = board.outcome(claim_draw=True)
    if outcome:
        out.append(f"**{describe_outcome(outcome)}**")
        out.append("")
        out.append(f"[▶ 開新的一局]({issue_link(repo, 'chess|new')})")
    else:
        check = "（被將軍！）" if board.is_check() else ""
        out.append(f"**輪到白棋{check}，選一步：**")
        out.append("")
        out.append("<details open><summary>所有合法走法</summary>")
        out.append("")
        out.append(render_moves(board, repo))
        out.append("")
        out.append("</details>")

    r = state["record"]
    out.append("")
    out.append(f"<sub>戰績　訪客 {r['white']} 勝 · AI {r['black']} 勝 · "
               f"和棋 {r['draw']}　｜　第 {board.fullmove_number} 回合</sub>")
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
        return "已經開了新的一局，輪到你下白棋！"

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
    write_svg(board_from(state))
    write_readme(render(state, repo))

    message += f"\n\n[回到棋盤](https://github.com/{repo})"
    if comment_file:
        Path(comment_file).write_text(message, encoding="utf-8")
    print(message)


if __name__ == "__main__":
    main()
