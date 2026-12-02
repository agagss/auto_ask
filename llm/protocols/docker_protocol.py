"""
docker_protocol.py - the DOCKER FOLDER rule: the LLM keeps the project's environment in the
reserved docker/ folder (the allowed names per language are local/docker_env.py's
LANGUAGE_FILES / COMMON_FILES; the agents refuse any other file there).

COMBINED_AGENT_PROMPT / COMBINED_AGENT_PROMPT_ZH here are the all-language prompt of
protocol_mixin with this rule added, so every chat gets it whether or not the run uses
Docker (a chat can be resumed later with "Run in Docker" on). The GUI's agent prompt comes
from this module. All file names and headers stay English in the Chinese version.
"""
from llm.protocols.protocol_mixin import COMBINED_AGENT_PROMPT as _BASE_PROMPT
from llm.protocols.protocol_mixin import COMBINED_AGENT_PROMPT_ZH as _BASE_PROMPT_ZH
from llm.protocols.resume_protocol import RESUME_RULE, RESUME_RULE_ZH

DOCKER_MARK = "DOCKER FOLDER"

DOCKER_RULE = """DOCKER FOLDER (the project's environment)
docker/ in the project folder is reserved for plain-text environment files. When a run uses Docker, the image every build, program and test runs in is built from them, and nothing is installed automatically: the image only has what these files list. Otherwise they are kept as the project's environment description.
only these files may be in docker/ (no other file, no subfolder, never a Dockerfile: it is generated), always sent whole with ### This is a newfile code: / ### This is a modified code: (never %%%):
- every code language: docker/apt-packages.txt - Debian/Ubuntu system packages, one per line (e.g. libsqlite3-dev)
- PYTHON: docker/python-version.txt (one line, e.g. 3.12) and docker/requirements.txt (pip format, one package per line, versions pinned: requests==2.32.3); pytest is always there
- JAVASCRIPT (Node): docker/node-version.txt (e.g. 22) and docker/npm-packages.txt (one per line, name@version); a package.json in the project is installed too (use it for ES-module .mjs imports)
- C++: docker/gcc-version.txt (e.g. 13); libraries come as -dev packages in docker/apt-packages.txt
- C#: docker/dotnet-version.txt (e.g. 8.0); NuGet packages stay in the .csproj
- JAVA: docker/java-version.txt (e.g. 21); Maven dependencies stay in pom.xml
- GO: docker/go-version.txt (e.g. 1.22); modules stay in go.mod
- LEAN 4: docker/lean-version.txt (an elan toolchain, e.g. leanprover/lean4:v4.9.0)
- WEB, LATEX, MARKDOWN, TEXT: no docker files
a version file holds one line; a missing one means the default (Python 3.12, Node 22, GCC 13, .NET 8.0, Java 21, Go 1.22, Lean stable); lines starting with # are comments
write the files the project needs in the same reply as the code that needs them, and keep them in step: a new third-party import = its package added in that reply; a package no longer used = removed
"""

DOCKER_RULE_ZH = """DOCKER FOLDER（项目的运行环境）
项目文件夹中的 docker/ 是保留文件夹，只存放纯文本的环境文件。运行使用 Docker 时，所有构建、程序和测试运行所在的镜像就是由这些文件构建的，并且不会自动安装任何东西：镜像里只有这些文件列出的内容。不使用 Docker 时，它们作为项目运行环境的说明保留。
docker/ 中只能有下列文件（不能有其他文件、子文件夹，也绝不能有 Dockerfile：它是自动生成的），并且总是用 ### This is a newfile code: / ### This is a modified code: 发送完整文件（绝不用 %%%）：
- 所有代码语言：docker/apt-packages.txt - Debian/Ubuntu 系统软件包，每行一个（例如 libsqlite3-dev）
- PYTHON：docker/python-version.txt（一行，例如 3.12）和 docker/requirements.txt（pip 格式，每行一个包，固定版本：requests==2.32.3）；pytest 总是已安装
- JAVASCRIPT (Node)：docker/node-version.txt（例如 22）和 docker/npm-packages.txt（每行一个，name@version）；项目中的 package.json 也会被安装（ES 模块 .mjs 的导入请用它）
- C++：docker/gcc-version.txt（例如 13）；库以 -dev 软件包的形式写进 docker/apt-packages.txt
- C#：docker/dotnet-version.txt（例如 8.0）；NuGet 包仍写在 .csproj 中
- JAVA：docker/java-version.txt（例如 21）；Maven 依赖仍写在 pom.xml 中
- GO：docker/go-version.txt（例如 1.22）；模块仍写在 go.mod 中
- LEAN 4：docker/lean-version.txt（一个 elan 工具链，例如 leanprover/lean4:v4.9.0）
- WEB、LATEX、MARKDOWN、文本：没有 docker 文件
版本文件只有一行；缺少时使用默认值（Python 3.12、Node 22、GCC 13、.NET 8.0、Java 21、Go 1.22、Lean stable）；以 # 开头的行是注释
在需要这些文件的代码所在的同一个回复中写好它们，并保持同步：新增第三方导入 = 在该回复中加上它的包；不再使用的包 = 删掉
"""

# The RESUMED CHAT rule (llm/protocols/resume_protocol.py) closes the prompt: how to
# answer the resume notice a continued chat starts with.
COMBINED_AGENT_PROMPT = (_BASE_PROMPT.rstrip("\n") + "\n\n" + DOCKER_RULE + "\n"
                         + RESUME_RULE)
COMBINED_AGENT_PROMPT_ZH = (_BASE_PROMPT_ZH.rstrip("\n") + "\n\n" + DOCKER_RULE_ZH + "\n"
                            + RESUME_RULE_ZH)
