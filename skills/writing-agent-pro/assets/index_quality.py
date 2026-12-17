#!/usr/bin/env python3
"""
索引质量提升脚本
用途：批量读语料文件首段+文件名，用更精准的关键词分类，降低"未分类"比例
用法：python3 index_quality.py <语料目录> <输出索引文件路径> <风格包代号>
"""

import os
import re
import sys
import collections

# 主题关键词映射表（按优先级匹配，命中即分类）
# 格式：(主题标签, [关键词列表])
TOPIC_RULES = [
    # === 保险产品类 ===
    ("重疾险", ["重疾", "大病", "癌症", "防癌", "重症"]),
    ("医疗险", ["医疗险", "高端医疗", "百万医疗", "住院"]),
    ("养老年金", ["养老", "年金", "退休", "养老金", "领取"]),
    ("增额寿", ["增额", "终身寿", "定额寿"]),
    ("分红险", ["分红", "红利", "演示利率"]),
    ("储蓄险", ["储蓄", "存钱", "攒钱", "理财险", "固收"]),
    ("寿险", ["定期寿", "杠杆寿", "身故"]),
    ("意外险", ["意外险", "意外伤害"]),
    ("教育金", ["教育金", "孩子", "少儿", "儿童保险", "娃"]),

    # === 销售场景类 ===
    ("客户案例", ["客户", "签单", "成交", "方案", "投保", "理赔案例"]),
    ("咨询费", ["咨询费", "付费咨询", "收咨询"]),
    ("活动量", ["活动量", "触达", "拜访", "1000个人"]),
    ("保单梳理", ["保单整理", "保单梳理", "保单托管"]),
    ("核保", ["核保", "健康告知", "体检"]),
    ("理赔", ["理赔", "拒赔", "报案"]),

    # === 职业方法论类 ===
    ("职业方法论", ["卖保险", "做保险", "保险人", "经纪人", "代理人", "行业", "业绩", "同行", "续期"]),
    ("自媒体运营", ["公众号", "视频号", "小红书", "直播", "拍视频", "朋友圈", "自媒体", "流量", "粉丝", "账号"]),
    ("日更", ["日更", "更新", "暴力更新", "连续", "打卡", "坚持"]),
    ("内容方法论", ["写作", "内容", "网感", "风格", "创作", "文案", "钩子", "标题"]),
    ("个人品牌", ["个人IP", "个人品牌", "自我介绍", "人设", "定位"]),
    ("团队管理", ["团队", "管理", "招募", "组员", "主管", "增员", "私董会"]),

    # === 财富心理类 ===
    ("财富心理", ["配得感", "不配得", "赚钱羞耻", "金钱观", "金钱", "财富", "心虚", "愧疚"]),
    ("知识商品化", ["咨询费", "付费", "知识付费", "会员", "频道", "订阅", "课程"]),

    # === 职业转型类 ===
    ("职业转型", ["转型", "裸辞", "辞职", "转行", "副业", "自由职业", "不上班", "个人事业"]),
    ("小众赛道", ["小众", "蓝海", "细分", "疗愈师", "新职业", "100种职业"]),
    ("年龄焦虑", ["30岁", "35岁", "40岁", "中年", "年龄", "老了", "人到中年"]),

    # === 疗愈/心理类 ===
    ("疗愈", ["疗愈", "心理", "情绪", "能量", "冥想", "正念", "灵数", "家族业力"]),
    ("热爱探索", ["热爱", "天赋", "兴趣", "喜欢", "天命", "找到"]),

    # === AI类 ===
    ("AI反思", ["AI", "ai", "人工智能", "GPT", "skill", "token", "Claude", "大模型"]),

    # === 理财投资类 ===
    ("理财投资", ["理财", "投资", "基金", "定投", "股票", "指数", "股息", "收租", "资产配置"]),
    ("极简方案", ["极简", "简单", "1+1", "组合", "下有保底"]),

    # === 心态/哲学类 ===
    ("真诚哲学", ["真诚", "坦诚", "懒", "笨办法", "老实"]),
    ("长期主义", ["长期", "复利", "坚持", "时间的朋友", "1000次", "质变"]),
    ("反权威", ["反权威", "批判", "拆穿", "割韭菜", "套路"]),

    # === 年度/节点类 ===
    ("年度总结", ["2024", "2025", "2026", "年度", "复盘", "总结", "新年", "计划"]),
    ("学员故事", ["学员故事", "学员", "行动营", "陪跑"]),
    ("建议清单", ["建议", "条建议", "指南", "步骤", "方法"]),
    ("趋势预判", ["未来", "趋势", "预判", "5年", "10年", "方向"]),
]


def classify_topic(filename, first_lines):
    """根据文件名+首段内容分类主题"""
    text = filename + " " + first_lines

    matched = []
    for topic, keywords in TOPIC_RULES:
        for kw in keywords:
            if kw in text:
                matched.append(topic)
                break

    if not matched:
        return "未分类"

    # 如果匹配多个，取第一个（按优先级）
    return matched[0]


def extract_first_lines(filepath, max_lines=30):
    """读取文件前N行作为首段"""
    try:
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            lines = []
            for i, line in enumerate(f):
                if i >= max_lines:
                    break
                line = line.strip()
                # 跳过空行、HTML样式、图片链接
                if line and not line.startswith('<') and not line.startswith('![') and not line.startswith('* {'):
                    lines.append(line)
            return ' '.join(lines[:10])  # 取前10个有效行
    except Exception:
        return ""


def main():
    if len(sys.argv) < 4:
        print("用法: python3 index_quality.py <语料目录> <输出索引文件> <风格包代号>")
        sys.exit(1)

    corpus_dir = sys.argv[1]
    output_file = sys.argv[2]
    blogger = sys.argv[3]

    # 收集所有 .md 文件
    files = []
    for f in os.listdir(corpus_dir):
        if f.endswith('.md') or f.endswith('.txt'):
            files.append(f)

    print(f"扫描到 {len(files)} 个文件")

    # 分类
    groups = collections.defaultdict(list)
    unclassified = []

    for fname in sorted(files):
        name = fname.replace('.md', '').replace('.txt', '')
        fpath = os.path.join(corpus_dir, fname)
        first_lines = extract_first_lines(fpath)
        topic = classify_topic(name, first_lines)

        groups[topic].append(name)
        if topic == "未分类":
            unclassified.append(name)

    # 统计
    total = len(files)
    classified = total - len(unclassified)
    rate = classified / total * 100 if total > 0 else 0

    print(f"已分类: {classified}/{total} ({rate:.1f}%)")
    print(f"未分类: {len(unclassified)}")

    # 按数量排序
    order = sorted(groups.keys(), key=lambda k: -len(groups[k]))

    # 生成索引文件
    out = []
    out.append(f'# {blogger} 写法晶体 · 轻量索引（v2 语义提升版）')
    out.append('')
    out.append(f'> 本索引覆盖全部{total}篇语料，按主题分组。使用文件名+首段关键词双重匹配分类。')
    out.append(f'> 分类率: {rate:.1f}%（已分类{classified}篇，未分类{len(unclassified)}篇）')
    out.append(f'> 核心层晶体见 `写法晶体/` 目录，其余文章待写文时按需补蒸馏。')
    out.append('')
    out.append('## 主题分布统计')
    out.append('')
    out.append('| 主题 | 篇数 | 占比 |')
    out.append('|------|------|------|')
    for topic in order:
        count = len(groups[topic])
        pct = count / total * 100
        out.append(f'| {topic} | {count} | {pct:.1f}% |')
    out.append(f'| **合计** | **{total}** | **100%** |')
    out.append('')
    out.append('---')
    out.append('')
    out.append('## 按主题分组')
    out.append('')

    for topic in order:
        titles = groups[topic]
        out.append(f'### {topic}（{len(titles)}篇）')
        out.append('')
        for t in sorted(titles)[:200]:
            out.append(f'- {t}')
        if len(titles) > 200:
            out.append(f'- ...（还有{len(titles)-200}篇）')
        out.append('')

    content = '\n'.join(out)
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(content)

    print(f"\n索引文件已生成: {output_file}")
    print(f"主题数: {len(groups)}")


if __name__ == '__main__':
    main()
