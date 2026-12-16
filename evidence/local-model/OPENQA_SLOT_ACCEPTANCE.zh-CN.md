# 开放附件问答：合成的整组答案门槛

此独立实验依赖同目录的 `openqa_negative_verifier.py`，不接产品、检索切窗、模型、提供方或网络。候选只能选定冻结题的两小问及原件跨度：文件名、物理行、从零开始的 Unicode 字符起点和不含末尾的终点。引用的辅助上下文必须是完整行。候选不能传值、改写引文或附带其他文字。

程序从固定合成原件重建值和引文，再用独立的冻结评分规则校验原件及小问归属。所有小问和必要上下文均通过才可得到整组答案；否则只返回同一句未核验提示，不露出部分答案、候选草稿或差错细节。两个问题共享同值，一个正确、一个错引的测试也必须整组扣留。

```sh
python3 -B -m unittest discover -s evidence/local-model -p 'test_openqa_*verifier.py' -v
python3 -B -m unittest discover -s evidence/local-model -p test_openqa_slot_acceptance.py -v
```

这是固定合成评分边界。既不证明开放语义理解，也不验证提供方、检索或发布门槛。
