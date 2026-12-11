# Ashley

Ashley 从本地《白银之城》客户端导出配置表和 Texture2D 图片。需要 Python 3.11 或更新版本。

在项目根目录安装虚拟环境：

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
```

游戏路径可指向安装目录，也可指向单独存放资源容器的目录。Ashley会递归查找资源文件。路径含空格时请加引号。

```powershell
ashley table 'D:\SilverPalaceLauncherCN\Silver Palace' -o .\output
ashley image 'D:\SilverPalaceLauncherCN\Silver Palace' -o .\output
```

- `table` 将表导出为 `tables/` 下的 JSON，同时保存 Protobuf schema和描述符。同名表按确定的顺序覆盖，补丁优先于同位置的基础包，`Saved` 中的包优先于基础安装目录。
- `image` 导出所有图片为png格式，保留mips和透明通道。
- 两条命令均使用内置的已知默认密钥。可重复指定 `--pattern` 仅处理匹配的资源，例如 `--pattern '*icon*'`。

遇到 Oodle 压缩时，Ashley 尝试加载安装目录中与当前 Python 架构兼容的 Oodle 库。也可用 `--oodle-library PATH` 指定库文件。图片解析支持 UE 5.4 的版本化 Zen 包和常见 Texture2D 像素格式。遇到不支持的格式或无法读取的数据时，导出继续处理其它资源并在清单中记录错误。退出码 `0` 表示导出完成，`1` 表示导出不完整，`2` 表示命令或输入错误。

## Oodle 解码库

如果客户端没有提供可加载的 Oodle 库，可以用 Git 和 Rust/Cargo 构建解码库。从 Ashley 根目录运行：

```powershell
git clone https://github.com/lvlvllvlvllvlvl/oozextract.git build/oozextract
git -C build/oozextract checkout 8acaeb2bc375dd56c413a83aae4e87156136fdac
python tools/build/oodle.py --source build/oozextract --work-dir build/oodle
```

从同一目录运行 Ashley 时会自动加载 `build/oodle/` 中的解码库。
