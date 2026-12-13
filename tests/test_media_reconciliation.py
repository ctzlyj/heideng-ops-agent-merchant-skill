"""A lost upload response is not resolved by a partial media inventory."""
from pathlib import Path
import sys
from unittest import TestCase, main
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT if (ROOT/'heideng_merchant').exists() else ROOT/'scripts'))
if (ROOT/'heideng_merchant').exists():
    from heideng_merchant.media_upload import named_images
else:
    from pop_refresh.media_upload import named_images

ROW=dict(imgId=1, imgUrl="jfs/one.jpg", imgName="one.jpg", categoryId=2)
INTENT=dict(zoneId="Z",categoryId=2)

def find(*pages):
    client=Mock()
    client.get.side_effect=list(pages)
    return named_images(client,INTENT,"one.jpg")

class MediaPages(TestCase):
    def test_short_page_with_next(self):
        first=dict(data=[ROW],hasMore=True)
        second=dict(data=[dict(ROW,imgId=2,imgUrl="jfs/two.jpg")],hasMore=False)
        self.assertEqual(len(find(first,second)),2)

    def test_incomplete_or_failed_lookup(self):
        for extra in [dict(partial=True),dict(success=False),dict(errorList=[dict(code=1)]),
                      dict(complete=False),dict(paginationData=dict(partial=True)),
                      dict(paginationData=dict(totalItems=1,currentPage=2)),
                      dict(paginationData=dict(totalItems=1,hasNextPage=True)),
                      dict(paginationData=dict(totalItems=0))]:
            with self.subTest(metadata=extra):
                self.assertIsNone(find(dict(data=[ROW],**extra)))
        for second in [dict(data=[]),dict(data=[ROW]),dict(data=[dict(ROW,imgId=2)],paginationData=dict(totalItems=3))]:
            self.assertIsNone(find(dict(data=[ROW],paginationData=dict(totalItems=2)),second))
        self.assertIsNone(find(dict(data=[ROW],totalPages=2),
                               dict(data=[dict(ROW,imgId=22,imgUrl="jfs/other")],totalPages=3)))

    def test_duplicate_rows_or_conflicting_media_id(self):
        for second in (ROW,dict(ROW,imgId=2),dict(ROW,imgId=None)):
            self.assertIsNone(find(dict(data=[ROW,second])))
        self.assertEqual(find(dict(data=[ROW])),{"jfs/one.jpg":ROW})


if __name__=="__main__":
    main()
