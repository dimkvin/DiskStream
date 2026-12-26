"""Vector mark embedded for both installed and standalone builds."""

SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256">
  <rect x="5" y="5" width="246" height="246" rx="60" fill="#090f23"/>
  <g fill="none" stroke-width="20" stroke-linecap="round" stroke-linejoin="round">
    <path d="M37 106 A94 94 0 0 1 199 67 L218 94 M218 50 V94 H174" stroke="#38f3dc"/>
    <path d="M219 150 A94 94 0 0 1 57 189 L38 162 M38 206 V162 H82" stroke="#ff5c9e"/>
    <circle cx="128" cy="128" r="26" stroke="#ecf6ff"/>
  </g>
</svg>
"""

# resources/dk.svg embedded like the app icon for standalone and onefile builds.
SIGNATURE = b"""<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="29 32 192 192" aria-label="dimkvin &#183; DK">
  <path fill="#ffdc8a" d="M47 61 113 94V161L47 195 65 162 91 148V108L65 94Z"/>
  <path fill="#db963e" d="M47 195 65 162 91 148 113 161Z"/>
  <path fill="#65f4e3" d="M44 101 65 115V141L44 155Z"/>
  <path fill="#ffe19a" d="M126 51 148 36V111L206 66 193 104 162 128 193 152 206 190 148 145V198L126 220Z"/>
  <path fill="#e5a645" d="M148 111 206 66 193 104 162 128 193 152 206 190 148 145 135 128Z"/>
</svg>
"""
