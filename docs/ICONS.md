# Application icon

The family dragon surrounds a gold open book. A graph of linked nodes rises
from the pages to represent connected knowledge. An amethyst-violet metallic
finish distinguishes Mopple's Hoard against a dark navy background.

- `app-icon.png`: 512 px launcher icon.
- `app-icon.ico`: Windows icon with 16, 32, 48, 64, 128 and 256 px frames.
- `client/public/icon-192.png`: 192 px web icon.
- `client/public/icon-512.png`: 512 px web icon.

All four assets derive from the same artwork. The web build copies the two web
icons into its static output. The full-size master is kept in the family Icons
directory as `Mopples hoard.png`. The launcher discovers the root PNG and
refreshes its revision automatically.

Created with the built-in image generation tool using the family icons as style
references. Brief: a circular amethyst dragon embracing an open gold book with
linked nodes, a dark navy background and no lettering.
