"""Built-in manual ethogram; independent of model prompts or network services."""

POSTURE_DEFINITIONS = {
    "standing": {
        "name": "站立（包含走动）",
        "name_en": "Standing",
        "definition": "躯干由四肢承重、胸腹和臀部未落地；静止站立和四肢交替迈步都归此类。",
    },
    "lateral_lying": {
        "name": "侧卧",
        "name_en": "Lateral Lying",
        "definition": (
            "躯干的一侧承重并接触地面，而非胸腹面承重；侧向伸展的肢体、身体侧面朝上可作辅助线索。"
        ),
    },
    "sternal_lying": {
        "name": "腹卧",
        "name_en": "Sternal Lying",
        "definition": (
            "胸骨/胸腹面朝下并接触地面，躯干没有被四肢整体撑离地；肢体常收在身体下方或两侧。"
        ),
    },
    "dog_sitting": {
        "name": "犬坐",
        "name_en": "Dog Sitting",
        "definition": "臀部/后躯着地，前肢伸展支撑抬起的前躯；前后躯的支撑方式不同，呈坐姿。",
    },
    "unknown": {
        "name": "姿态未知",
        "name_en": "Unknown",
        "definition": (
            "遮挡、分辨率不足、转换或跪姿等使四种姿态无法可靠区分；"
            "看出在躺但分不清侧卧和腹卧时也选此项。"
        ),
    },
}

RELATION_DEFINITIONS = {
    "drinking_from": {
        "name": "饮水",
        "name_en": "Drinking From",
        "definition": (
            "嘴/吻部实际接合指定饮水器的有效出水口或饮水面，头嘴姿态/局部动作与取水一致。"
        ),
    },
    "feeding_from": {
        "name": "采食",
        "name_en": "Feeding From",
        "definition": ("头嘴实际进入指定食槽取食口或接合饲料区，且可见姿态/局部动作与取食一致。"),
    },
    "attacking": {
        "name": "攻击",
        "name_en": "Attacking",
        "definition": (
            "主体对目标实施清晰的主动咬击、快速头撞或明显有力推挤；"
            "用动作发起与接触/位移证据确定方向。"
        ),
    },
}
