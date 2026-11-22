from llm.protocols.protocol_mixin import (CODE_WINDOW_PROMPT, CODE_WINDOW_PROMPT_ZH,
                                          code_tests_prompt, code_tests_prompt_zh)


GO_SCRIPT_PROMPT = CODE_WINDOW_PROMPT + (
    "\n"
    "GO\n"
    "the code is Go (a module with go.mod), standard library only unless the "
    "task names a third-party module; third-party modules are added with "
    "go mod tidy, so never write go.sum\n"
    "a package is a folder: every .go file in one folder has the same package "
    "clause; a package is imported by the module path plus its folder, e.g. with "
    "module app the file geometry/shape.go (package geometry) is imported as "
    "\"app/geometry\"; the module path is given with the project state\n"
    "the program that is run is the folder whose files are package main with "
    "func main(); a library has no package main; every package of the module "
    "must compile (go build ./...)\n"
    "unused imports and unused local variables are compile errors; only "
    "Capitalized identifiers are visible from other packages\n"
    "return errors as error values (errors.New, fmt.Errorf with %w); panic only "
    "for programmer mistakes; no os.Exit or log.Fatal outside main\n"
    "use structs with methods and small interfaces as much as possible; keep a "
    "type and its methods in one file\n"
    "declarations are written [function, name], [method, Receiver.name], "
    "[struct, name], [interface, name] and [type, name] (other named types); "
    "Receiver is the receiver's type name without * or type parameters, e.g. "
    "func (c *Cache[K, V]) Get(...) is [method, Cache.Get]; all of them are top "
    "level, so a method is never nested under its struct: write "
    "[[method, Cache.Get]], not [[struct, Cache], [method, Get]]; "
    "func main() is [function, main]\n"
    "[[imports]] is the whole import section: a modified window replaces it "
    "(send the complete import ( ... ) block), an added window puts complete "
    "import \"pkg\" lines after it\n"
    "const and var blocks and init() functions are not declarations here: "
    "change them with a whole-file rewrite\n"
)


GO_TESTS_PROMPT = code_tests_prompt("Go", (
    "one Go test file: package autotest, import \"testing\", one or more "
    "func TestXxx(t *testing.T) that check with if + "
    "t.Errorf(\"expected %v, got %v\", want, got) (t.Fatalf when the rest of "
    "the test can't go on); at least one Test function, no func main, no TestMain\n"
    "it is run as go test -v <test file> from the project folder, outside every "
    "project package, so import project packages by their import path (module "
    "path + folder, e.g. \"app/geometry\") and use only their exported "
    "identifiers; package main can't be imported, so test the packages that "
    "hold the logic\n"
))


GO_AGENT_PROMPT = GO_SCRIPT_PROMPT + GO_TESTS_PROMPT


# Chinese version (shown by the GUI in 中文 mode); the reply-format keywords stay English.
GO_SCRIPT_PROMPT_ZH = CODE_WINDOW_PROMPT_ZH + (
    "\n"
    "GO\n"
    "代码为 Go（带 go.mod 的模块），除非任务指定了第三方模块，否则只使用标准库；"
    "第三方模块通过 go mod tidy 添加，所以绝不要写 go.sum\n"
    "一个包就是一个文件夹：同一文件夹中的每个 .go 文件都有相同的 package 子句；包通过"
    "模块路径加文件夹导入，例如模块为 app 时，文件 geometry/shape.go（package geometry）"
    "以 \"app/geometry\" 导入；模块路径会随项目状态一起给出\n"
    "被运行的程序是其文件为 package main 且带 func main() 的文件夹；库没有 package main；"
    "模块中的每个包都必须能编译（go build ./...）\n"
    "未使用的导入和未使用的局部变量都是编译错误；只有首字母大写的标识符对其他包可见\n"
    "用 error 值返回错误（errors.New、带 %w 的 fmt.Errorf）；只在程序员错误时 panic；"
    "main 之外不要 os.Exit 或 log.Fatal\n"
    "尽可能使用带方法的结构体和小接口；把一个类型和它的方法放在同一个文件中\n"
    "声明写作 [function, name]、[method, Receiver.name]、[struct, name]、"
    "[interface, name] 和 [type, name]（其他命名类型）；Receiver 是接收者的类型名，"
    "不带 * 和类型参数，例如 func (c *Cache[K, V]) Get(...) 是 [method, Cache.Get]；"
    "它们都是顶层声明，所以方法绝不嵌套在其结构体之下：写 [[method, Cache.Get]]，"
    "而不是 [[struct, Cache], [method, Get]]；func main() 是 [function, main]\n"
    "[[imports]] 是整个 import 部分：modified 窗口替换它（发送完整的 import ( ... ) 块），"
    "added 窗口在它之后添加完整的 import \"pkg\" 行\n"
    "const 和 var 块以及 init() 函数在这里不算声明：用整文件重写来修改它们\n"
)


GO_TESTS_PROMPT_ZH = code_tests_prompt_zh("Go", (
    "一个 Go 测试文件：package autotest，import \"testing\"，一个或多个 "
    "func TestXxx(t *testing.T)，用 if + t.Errorf(\"expected %v, got %v\", want, got) 检查"
    "（测试无法继续时用 t.Fatalf）；至少一个 Test 函数，不要 func main，不要 TestMain\n"
    "它从项目文件夹以 go test -v <test file> 的方式运行，位于所有项目包之外，所以按导入路径"
    "（模块路径 + 文件夹，例如 \"app/geometry\"）导入项目包，只使用它们导出的标识符；"
    "package main 不能被导入，所以测试包含逻辑的那些包\n"
))


GO_AGENT_PROMPT_ZH = GO_SCRIPT_PROMPT_ZH + GO_TESTS_PROMPT_ZH
