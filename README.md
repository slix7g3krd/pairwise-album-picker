# pairwise-album-picker

## 领域

应用开发

## 主题

相册多选与原图上传

## 说明

顺序按选择次序、原图按原始尺寸、超限按保留。

## 目录

- `mobile/__init__.py`
- `mobile/albumpick.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_albumpick.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
