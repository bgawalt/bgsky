"""Brian Gawalt (BG) posts to BlueSky (or maybe some other AT Proto outlet).

Dependencies needed:
  pip3 install requests

Much thanks to Ian Klatz's ATProtoTools:
    https://klatz.co
    https://github.com/ianklatzco/atprototools/

## Example usage

```
import bgsky

if __name__ == '__main__':
  creds = bgsky.Credentials(
    host='https://bsky.social', username='brian.gawalt.com', password='letmein'    
  )
  builder = bgsky.PostBuilder(creds)
  builder.add_text("What's your favorite scary movie?")
  builder.add_link('Take our poll!', 'https://gawalt.com/moviepoll.html')
  builder.add_text(' ')
  builder.add_tag('movies')
  builder.post()
```

The `add_image` method requires you to have the raw bytes of the image file,
plus the width and height of the image in pixels.  (If you don't provide that
metadata, your images wind up letterboxed to a square aspect ratio, and this
library does not want that for you.)

## Building `Credentials`

The credentials class is most easily managed with its `from_jsonfile`
constructor.  Pass it a filename for a text file that describes a single JSON
object with the following string-valued keys:

*  `'username'` (required): your username on that server -- whatever string
    appears after "@" on your profile, use that.  I use "brian.gawalt.com".
*  `'password'` (required): a password for that username on that server;
      app-specific passwords work here and are encouraged.
*  `'host'` (optional): the server hosting your PDS.  I use https://bsky.social,
      and that's used as the default if you don't provide one explicitly.
      (I.e., it's the module constant `bgsky.DEFAULT_HOST`.)


This just parses the text file into a `dict[str, str]` and passes it to the
other constructor function, `from_dict`.  And that's just doing the very simple
direct construction that you see in `Example Usage` above.  But keeping the
creds in a textfile seems like the normal usecase, where you're doing secrets
management by just having a file with the secrets in it.
  
## TODO

*  This should support OAuth
*  How does `"host"` in the credentials relate to the user's PDS?
*  Fetch replies
  *  Dedicated reply/post class?
  *  Separate DEFAULT_HOSTS for logged in v not?
*  Quote posts
*  Likes
"""


import dataclasses
import datetime
import enum
import json
import sys
import typing

import requests


# Where to send posts to, by default:
DEFAULT_HOST = 'https://bsky.social'


# TODO Support OAuth
class Credentials:

  def __init__(
      self, username: str,  password: str,  host: str = DEFAULT_HOST
  ):
    self._host = host
    token_request_params = {'identifier': username, 'password': password}
    resp = requests.post(
      f'{host}/xrpc/com.atproto.server.createSession',
      json=token_request_params
    )
    self._auth_token = resp.json().get('accessJwt')
    if self._auth_token is None:
      raise ValueError('Whoopsie doodle, bad response: ' + str(resp.json()))
    self._did = resp.json().get('did')

  @property
  def auth_token(self) -> str:
    return self._auth_token

  @property
  def did(self) -> str:
    return self._did

  @property
  def host(self) -> str:
     return self._host

  @staticmethod
  def from_jsonfile(json_filename: str) -> 'Credentials':
    config = {}
    with open(json_filename, 'rt') as infile:
      json_text = infile.read()
    config = json.loads(json_text)
    return Credentials(
        username=config['username'],
        password=config['password'],
        host=config['host'],
      )

  @staticmethod
  def from_dict(config: dict[str, str]) -> 'Credentials':
    for req_key in ['password', 'username']:
      if req_key not in config:
        raise ValueError(f"Creds config missing required key '{req_key}'")
    return Credentials(
      username=config['username'],
      password=config['password'],
      host=config.get('host', DEFAULT_HOST)
    )


# TODO: Quote post
@enum.unique
class EmbedState(enum.IntEnum):
  """What's a PostBuilder got going on its one `embed` slot?"""
  NONE = 1  # Nothing
  IMG = 2  # One or more images


@dataclasses.dataclass
class PostID:
  """ID numbers for a particular bsky post."""
  uri: str
  cid: str

  def __post_init__(self):
    if not self.uri.startswith('at://did:'):
      raise ValueError(f'Invalid uri: "{self.uri}"')
    if len(self.cid) != 59:
      raise ValueError(f'Invalid cid; bad length: "{self.cid}"')
    if not all(ch == ch.lower() and ch.isalnum() for ch in self.cid):
      raise ValueError(
        f'Invalid characters in cid (valid set: [a-z0-9]): "{self.cid}"')


# TODO support mentions
class PostBuilder:

  def __init__(self, creds: Credentials, langs: tuple[str, ...] = ('en-US',)):
    self._creds = creds
    self._langs = langs
    self._text_segments = []
    self._text_byte_len = 0
    self._facets = []
    self._img_blobrefs = []
    self._img_dims = []  # (width, height) pixel tuples
    self._img_alts = []

  @property
  def embed_state(self) -> EmbedState:
    if self._img_blobrefs:
      return EmbedState.IMG
    return EmbedState.NONE

  def add_text(self, text: str):
    self._text_segments.append(text)
    self._text_byte_len += len(text.encode('UTF-8'))

  def add_link(self, link_text: str, url: str):
    link_text_len = len(link_text.encode('UTF-8'))
    facet = {
      'index': {
        'byteStart': self._text_byte_len,
        'byteEnd': self._text_byte_len + link_text_len
      },
      'features': [
        {            
          '$type': 'app.bsky.richtext.facet#link',
          'uri': url,
        }
      ]
    }
    self._text_segments.append(link_text)
    self._text_byte_len += link_text_len
    self._facets.append(facet)

  def add_hashtag(self, tag: str, num_hashes: int = 1):
    """Add a hashtag as the next segment of the post.
    
    `tag` should not start with '#'.  This method appends the octothorpes
    automatically in the displayed text, and the tag being indexed always has
    one less octothorpe than the display.  (The official lexicon doc calls the
    `num_hashes = 2` case 'double hash tags'.)

    The default here does what you want: calling `add_hashtag('myhashtag')`
    displays '#myhashtag' with a link that takes you to everyone else who used
    that tag (where the string that is indexed is 'myhashtag'.)

    Raises:
      ValueError: when `tag` starts with an octothorpe.
    """
    if tag[0] == '#':
      raise ValueError("`tag` cannot start with '#'")
    tag_text = ('#' * num_hashes) + tag
    tag_text_len = len(tag_text.encode('UTF-8'))
    facet = {
      'index': {
        'byteStart': self._text_byte_len,
        'byteEnd': self._text_byte_len + tag_text_len
      },
      'features': [
        {            
          '$type': 'app.bsky.richtext.facet#tag',
          'tag': ('#' * (num_hashes - 1)) + tag,
        }
      ]
    }
    self._text_segments.append(tag_text)
    self._text_byte_len += tag_text_len
    self._facets.append(facet)

  # TODO: Support PNGs.  (And other formats?  Webp?)
  # TODO: Aren't there image carousels now, with many more than four images?
  def add_image(self, img: bytes, width: int, height: int, alt_text: str = ''):
    """Add an image (as represented in its bytestring) to the post.
    
    This immediately uploads the given bytes to the user's PDS as a blob.
    The blobref returned from this upload is saved in `self`, waiting for you to
    call `post()`.

    Args:
      img: The bytes of the image. (JPEG only, for now)
      width: Width of the image, in pixels
      height: Height of the image, in pixels
      alt_text: Text describing the image
    """
    if self.embed_state not in (EmbedState.NONE, EmbedState.IMG):
      raise RuntimeError(
        f'Cannot add images to post with embed of {self.embed_state.name}'
      )
    if len(self._img_blobrefs) == 4:
      raise ValueError('Cannot embed more than four images per post.')
    if len(img) > 2_000_000:
      raise ValueError(f'img is too many bytes: {len(img)}')
    upload_header = {
      'Authorization': 'Bearer ' + self._creds.auth_token,
      'Content-Type': 'image/jpeg',  # TODO: support additional image types
    }
    upload_resp = requests.post(
      f'{self._creds.host}/xrpc/com.atproto.repo.uploadBlob',
      data=img,
      headers=upload_header
    )
    upload_resp.raise_for_status()
    self._img_blobrefs.append(upload_resp.json()['blob'])
    self._img_dims.append((width, height))
    self._img_alts.append(alt_text)

  def post(self, timestamp_iso: str | None = None) -> requests.Response:
    if timestamp_iso is None:
      dtime_now = datetime.datetime.now(datetime.timezone.utc)
      timestamp_iso = dtime_now.isoformat().replace('+00:00', 'Z')
    text_content = ''.join(self._text_segments)
    record: dict[str, typing.Any] = {
      '$type': 'app.bsky.feed.post',
      'createdAt': timestamp_iso,
      'text': text_content,
    }
    if self._langs:
      record['langs'] = list(self._langs)
    if self._facets:
      record['facets'] = list(self._facets)

    if self._img_blobrefs:
      imgs = []
      for img_tuple in zip(self._img_blobrefs, self._img_alts, self._img_dims):
        ref, alt_text, (width, height) = img_tuple
        img = {
          'image': ref,
          'aspectRatio': {'width': width, 'height': height},
        }
        img['alt'] = alt_text
        imgs.append(img)
      record['embed'] = {
        '$type': 'app.bsky.embed.images',
        'images': imgs,
      }

    msg_hdrs = {'Authorization': 'Bearer ' + self._creds.auth_token}
    msg_data = {
      'collection': 'app.bsky.feed.post',
      '$type': 'app.bsky.feed.post',
      'repo': self._creds.did,
      'record': record,
    }
    msg_resp = requests.post(
      f'{self._creds.host}/xrpc/com.atproto.repo.createRecord',
      json=msg_data,
      headers=msg_hdrs
    )
    try:
      msg_resp.raise_for_status()
    except requests.exceptions.HTTPError as http_err:
      print(
        http_err.response.text if http_err.response is not None
        else '[No response]'
      )
      raise
    return msg_resp


def get_replies():
  at_uri = (
    'at://did:plc:43nhmzgiugf65gwskj3kpfj5/app.bsky.feed.post/3n3qnvuw35a2d'
  )

  thread_res = requests.get(
      f'https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread',
      params={"uri": at_uri, "depth": 1, "parentHeight": 0},
  )
  print(json.dumps(thread_res.json(), indent=3))
  return


def main():
  get_replies()
  return
  creds = Credentials.from_jsonfile(sys.argv[1])
  builder = PostBuilder(creds)
  builder.add_text(
    'another message, i am just trying to peek at what response objects look like'
  )
  resp = builder.post()
  print(resp.json())


if __name__ == '__main__':
  main()