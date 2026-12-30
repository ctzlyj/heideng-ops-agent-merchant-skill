"""Compare the official shop observation with this profile's previous registration."""


def _is_digits(value):
    if isinstance(value, bool):
        return False
    text = str(value or '')
    return bool(text) and text.isascii() and text.isdigit()


def same_official_ids(registered, identity):
    if not isinstance(registered, dict) or not isinstance(identity, dict):
        return False
    r_sid, r_vid = str(registered.get('shopId') or ''), str(registered.get('venderId') or '')
    i_sid, i_vid = str(identity.get('shopId') or ''), str(identity.get('venderId') or '')
    return (
        _is_digits(r_sid)
        and _is_digits(r_vid)
        and _is_digits(i_sid)
        and _is_digits(i_vid)
        and r_sid == i_sid
        and r_vid == i_vid
    )


def registration_issue(registry, profile, identity):
    if not isinstance(registry, dict) or not isinstance(registry.get('profiles'), dict):
        return '原店铺登记不能读取，未覆盖。'
    profiles = registry['profiles']
    if profile not in profiles:
        return None
    registered = profiles[profile]
    if not isinstance(registered, dict):
        return '原 Profile 的店铺登记不能读取，未覆盖。'
    if not isinstance(identity, dict):
        return '官方核店与原 Profile 的已登记身份不一致。'
    for key in ('shopId', 'venderId', 'shopName'):
        if key == 'shopName':
            if not (registered.get('lastVerifiedAt') or registered.get('shopId')):
                continue  # A new profile may still carry the user's working name.
            if same_official_ids(registered, identity):
                continue  # Official shop rename with unchanged numeric shopId and venderId.
        if registered.get(key) and str(registered[key]) != str(identity.get(key) or ''):
            return '官方核店与原 Profile 的已登记身份不一致。'
    return None
