"""Original scalable artwork for installations without a local product render pack."""
from math import cos, radians, sin

MATERIALS = """
<linearGradient id="porcelain" x2=".9" y2="1" gradientUnits="objectBoundingBox">
 <stop stop-color="#fcfff9"/><stop offset=".28" stop-color="#e5ebe4"/>
 <stop offset=".65" stop-color="#cdd7d0"/><stop offset="1" stop-color="#96a59e"/>
</linearGradient>
<linearGradient id="front" x2="0" y2="1">
 <stop stop-color="#b1bfb8"/><stop offset=".05" stop-color="#e8eee9"/>
 <stop offset=".42" stop-color="#ecf1ed"/><stop offset=".87" stop-color="#cbd6ce"/>
 <stop offset="1" stop-color="#a4b5ab"/>
</linearGradient>
<linearGradient id="rim" x2=".15" y2="1">
 <stop stop-color="#8e9c96"/><stop offset=".45" stop-color="#c8d4cb"/><stop offset="1" stop-color="#f2f6ef"/>
</linearGradient>
<radialGradient id="socket" cx=".44" cy=".28" r=".8">
 <stop stop-color="#83948b"/><stop offset=".6" stop-color="#a9b7ae"/><stop offset="1" stop-color="#e8efe8"/>
</radialGradient>
<pattern id="mesh" patternUnits="userSpaceOnUse" width="5" height="5">
 <rect width="5" height="5" fill="#3a4541"/><circle cx="2" cy="2" r="1.25" fill="#17211c"/>
</pattern>"""

BUD = """
<g stroke="#87978d" stroke-width="1.7" stroke-linejoin="round">
 <path d="M8 -40 C30 -49 58 -33 55 -2 L47 112 Q45 131 24 130 Q4 129 6 115 L10 31Z" fill="url(#porcelain)"/>
 <path d="M13 116 Q25 124 45 117 Q40 131 24 128 Q15 128 13 123Z" fill="url(#mesh)"/>
 <path d="M9 -12 Q58 -43 65 -74 C76 -120 35 -146 0 -136 C-41 -125 -69 -96 -66 -59 C-63 -22 -31 -1 9 -12Z" fill="url(#porcelain)"/>
 <path d="M23 -109 Q31 -118 43 -116 Q51 -113 48 -105 Q42 -96 28 -94 Q18 -96 23 -109Z" fill="url(#mesh)"/>
 <path d="M-28 -90 C-50 -110 -82 -104 -92 -83 C-104 -56 -95 -32 -76 -23 C-55 -13 -31 -27 -19 -48 Q-9 -73 -28 -90Z" fill="url(#front)"/>
 <ellipse cx="-77" cy="-61" rx="14" ry="25" transform="rotate(-13 -77 -61)" fill="url(#socket)"/>
 <ellipse cx="-79" cy="-61" rx="7.5" ry="15" transform="rotate(-13 -79 -61)" fill="url(#mesh)" stroke="none"/>
</g>"""

def lid_front(amount):
    angle = radians(115) * amount
    return 400 + 38 * cos(angle) - 184 * sin(angle)


def case_art(amount):
    front = lid_front(amount)
    height = 27 + 80 * max(0, cos(radians(115) * amount))
    cap = f'<path d="M226 {front} Q226 {front-height} 319 {front-height} H679 Q774 {front-height} 774 {front} Q502 {front+13} 226 {front}Z" fill="url(#porcelain)" stroke="#acb9b0" stroke-width="2"/>'
    inside = ''
    if front < 400:
        # The outer shell wraps the recessed inner face all the way to the hinge.
        # A flat cap behind the cavities would leave a detached strip at full travel.
        shell_top = front - height * .32
        cap = (f'<rect x="223" y="{shell_top}" width="554" height="{406-shell_top}" '
               f'rx="78" ry="{min(68, (406-shell_top)/2)}" fill="url(#porcelain)"/>')
        depth = (400 - front) / 196
        inside = f"""<g transform="translate(228 {front}) scale(1 {depth})">
         <rect width="544" height="196" rx="76" fill="url(#rim)" stroke="#b6c3b9" stroke-width="3"/>
         <rect x="15" y="13" width="514" height="171" rx="67" fill="#dce4dc"/>
         <path d="M45 104 Q47 39 119 35 Q193 29 241 78 Q259 111 225 143 Q191 168 112 157 Q45 153 45 104Z" fill="url(#socket)"/>
         <path d="M499 104 Q497 39 425 35 Q351 29 303 78 Q285 111 319 143 Q353 168 432 157 Q499 153 499 104Z" fill="url(#socket)"/>
        </g>"""
    base = """<path d="M226 431 Q233 396 301 392 H699 Q765 394 774 431 L774 451 H226Z" fill="url(#rim)"/>
     <path d="M226 438 Q500 452 774 438 L771 570 Q768 656 679 666 Q502 678 321 666 Q233 659 229 573Z" fill="url(#front)" stroke="#aab7ae" stroke-width="2"/>
     <path d="M232 439 Q500 451 768 439" fill="none" stroke="#82948a" stroke-width="3"/>
     <circle cx="501" cy="489" r="4" fill="#81a788"/><circle cx="500" cy="488" r="1.4" fill="#cfedd0"/>"""
    return (base + cap) if amount == 0 else (cap + inside + base)


def frame_svg(group, number):
    t = number / 40
    view = '0 0 1000 800'
    if group == 'case':
        art = case_art(t)
    else:
        left = group.endswith('left')
        seated = group.startswith('seated-')
        pos = 0 if seated else t
        sign = -1 if left else 1
        x = 500 + sign * (115 + pos * 104)
        y = 462 - pos * 265
        tilt = sign * (1 - pos) * 14
        bud = f'<g transform="translate({x} {y}) rotate({tilt}) scale({sign} 1)">{BUD}</g>'
        # The rim hides the stems in their sockets; the lid uncovers the heads.
        upper = max(0, lid_front(t) + 9) if seated else 0
        bottom = 438 if seated else 438 + pos * 280
        art = f'<defs><clipPath id="cut"><rect y="{upper}" width="1000" height="{max(0, bottom-upper)}"/></clipPath></defs><g clip-path="url(#cut)">{bud}</g>'
        if group.startswith('focus-'):
            view = '158 38 230 310' if left else '594 46 232 306'
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}"><defs>{MATERIALS}</defs>{art}</svg>'
