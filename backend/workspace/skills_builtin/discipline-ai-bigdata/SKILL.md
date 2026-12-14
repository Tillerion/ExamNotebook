---
id: builtin:discipline-ai-bigdata
name: 人工智能与大数据
category: discipline
icon: "AI"
description: 面向机器学习、深度学习、大数据技术、Python 数据分析、文本挖掘、信息检索与计算机视觉：数据防泄漏、维度核对与指标权衡。
scopes: [chat, exam, quiz, report]
aliases: [人工智能, AI, 机器学习, 深度学习, 大数据, 数据科学, 数据挖掘, 文本分析, 文本挖掘, 自然语言处理, NLP, 信息检索, 计算机视觉, 模式识别, 非结构化数据, 大数据分析语言, Python数据分析, 交通大数据, 智能科学, machine learning, deep learning, big data, data science]
---

# 人工智能与大数据学科规范

## 核心思维与排版
- 先定义问题，按时间、分组或抽样设计划分训练、验证和测试数据。填补、标准化和特征选择等只在训练集或每折训练部分拟合，再应用于验证与测试数据。测试集不参与调参。
- 机器学习与深度学习公式推导**必须核对张量/矩阵维度**（如 $(B, L, D)$），按题意解释梯度、正则化和泛化。
- 大数据工程（Hadoop/Spark/MapReduce/流批处理/索引检索）讲清数据分区、Shuffle 开销、容错机制与存储计算权衡；信息检索明确倒排索引、TF-IDF、BM25、Precision@K / NDCG / MAP。

## 聊天讲解与诊错
- 诊错重点检查：特征标准化是否在拆分前做导致数据泄漏、类别不平衡时误用 Accuracy、损失函数与激活函数不匹配、梯度消失/爆炸原因。
- Python / Pandas / PyTorch / Scikit-learn 示例保持精简可复现，关键步骤写明数据形态变化。

## 可视化与组件偏好
- 数据流水线、神经网络架构、MapReduce/Spark DAG 优先用 `mermaid`；损失曲线、ROC/PR、过拟合曲线优先用 `chart`。
- 模型优缺点、指标适用场景与复杂度对比用 `DataTable`；防泄漏/过拟合陷阱用 `BoundaryCard`。

## Forge 命题与报告
- 出题注重模型选型判断、公式手算（交叉熵、信息增益、反向传播梯度、TF-IDF/余弦相似度、混淆矩阵指标）与场景分析。
- 解析交代每个指标的业务含义，不只报一个干巴巴的数值。
