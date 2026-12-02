from llm.protocols.protocol_mixin import DOCUMENT_AGENT_PROMPT, DOCUMENT_AGENT_PROMPT_ZH

DEFAULT_LATEX_CASCADE_LEVELS = [
    "section",
    "subsection",
    "subsubsection",
    "defination",
    "example",
    "remark",
    "proof"
]

LATEX_FORMAT_PROMPT = r'''
use exactly the following format:
\documentclass[12pt]{article}

% Packages
\usepackage[utf8]{inputenc}
\usepackage{amsmath}
\usepackage{amssymb}
\usepackage{amsthm}
\usepackage{geometry}

\geometry{margin=1in}

% Theorem environments
\newtheorem{theorem}{Theorem}[section]
\newtheorem{definition}{Definition}[section]
\newtheorem{lemma}{Lemma}[section]
\newtheorem{example}{Example}[section]
\newtheorem{remark}{Remark}[section]
\newtheorem{proof}{Proof}[section]

dont put text outside a \newtheorem{} section, for each section and \newtheorem{}(including proof and remark etc) above, add a [xxx]\(for definition etc) or {xxx}(for section etc) at the very start of the block to tell whats inside, keep each section concise, use minimum words
'''


LATEX_AGENT_PROMPT = DOCUMENT_AGENT_PROMPT + LATEX_FORMAT_PROMPT


# Chinese version (shown by the GUI in 中文 mode); the LaTeX template and the
# reply-format keywords stay English.
LATEX_FORMAT_PROMPT_ZH = r'''
严格使用以下格式：
\documentclass[12pt]{article}

% Packages
\usepackage[utf8]{inputenc}
\usepackage{amsmath}
\usepackage{amssymb}
\usepackage{amsthm}
\usepackage{geometry}

\geometry{margin=1in}

% Theorem environments
\newtheorem{theorem}{Theorem}[section]
\newtheorem{definition}{Definition}[section]
\newtheorem{lemma}{Lemma}[section]
\newtheorem{example}{Example}[section]
\newtheorem{remark}{Remark}[section]
\newtheorem{proof}{Proof}[section]

不要把文字放在 \newtheorem{} 环境之外；对上面的每个 section 和 \newtheorem{}（包括 proof 和 remark 等），在块的最开头加上 [xxx]（用于 definition 等）或 {xxx}（用于 section 等）说明其中内容；每个部分保持简洁，用尽量少的字
'''


LATEX_AGENT_PROMPT_ZH = DOCUMENT_AGENT_PROMPT_ZH + LATEX_FORMAT_PROMPT_ZH
