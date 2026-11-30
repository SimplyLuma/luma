' SPDX-License-Identifier: MPL-2.0
' True for http(s) URLs whose host is a private, link-local or loopback IPv4 literal.
' The channel plays only what the Luma sender on this network serves.
function IsLanUrl(url as Dynamic) as Boolean
    if url = invalid or Type(url) <> "roString" and Type(url) <> "String" then return false
    re = CreateObject("roRegex", "^https?://([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})(:[0-9]{1,5})?/", "")
    parts = re.Match(url)
    if parts.Count() < 5 then return false
    a = parts[1].ToInt()
    b = parts[2].ToInt()
    if a = 10 or a = 127 then return true
    if a = 192 and b = 168 then return true
    if a = 172 and b >= 16 and b <= 31 then return true
    if a = 169 and b = 254 then return true
    return false
end function
