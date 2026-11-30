class BiliVideoInfo:
    def __init__(
        self,
        aid: int,
        cid: int,
        bvid: str,
        title: str,
        cover: str,
        duration: int,
        stats: dict,
        owner_name: str = "",
        owner_mid: int = 0,
    ):
        self.aid = aid
        self.cid = cid
        self.bvid = bvid
        self.title = title
        self.cover = cover
        self.duration = duration
        self.stats = stats
        self.owner_name = owner_name
        self.owner_mid = owner_mid      # 主播 UID（用于黑名单过滤）

    def to_dict(self) -> dict:
        return {
            "aid": self.aid,
            "cid": self.cid,
            "bvid": self.bvid,
            "title": self.title,
            "cover": self.cover,
            "duration": self.duration,
            "stats": self.stats,
            "owner_name": self.owner_name,
            "owner_mid": self.owner_mid,
        }
