"""切区与当前钓鱼共用的鱼区开放判定。"""


def check_zone_availability(zone, now, festival_service=None):
    """返回阻止原因与提示；调用方决定是否将当前玩家迁回初始鱼区。"""
    if not zone.is_active:
        return "inactive", "该钓鱼区域暂未开放"
    if zone.available_from and now < zone.available_from:
        return "upcoming", f"该钓鱼区域将在 {zone.available_from.strftime('%Y-%m-%d %H:%M')} 开放"
    if zone.available_until and now > zone.available_until:
        return "expired", f"该钓鱼区域已于 {zone.available_until.strftime('%Y-%m-%d %H:%M')} 关闭"
    if festival_service is not None:
        locked, message = festival_service.is_zone_locked_by_inactive_event(zone.id, now)
        if locked:
            return "festival_closed", message
    return None, None
