import mimetypes
from pathlib import PurePosixPath
from typing import Any, Optional
from urllib.parse import quote

import boto3


def create_s3_client(
    *,
    region: str = "eu-west-2",
    profile_name: Optional[str] = None,
) -> Any:
    """Create an S3 client using the default credentials or a specified profile."""
    session = boto3.Session(profile_name=profile_name, region_name=region)
    return session.client("s3")


def create_presigned_view_url(s3_client: Any, bucket: str, key: str, expires_in: int = 600) -> str:
    """
    Approach used by the consultation detail page

    Return a short-lived URL (10 minutes by default) that opens the S3 object in a new browser tab rather than downloading it.
    Sends the browser directly to the S3 object.
    User doesn't need S3 credentials:
        The presigned URL temporarily grants access using the app's permissions.
        However, their browser still needs network access to the S3 endpoint.

    E.g. (see _documents_table in views/consultation.py)
    @st.fragment(run_every="4m")
    def documents_table(documents):
        rows = [{"View": create_presigned_view_url(s3_client, document["bucket"], document["key"])} for document in documents]
        st.dataframe(
            pd.DataFrame(rows),
            column_config={"View": st.column_config.LinkColumn("View", display_text="View document")},
        )

    Platform Engineer response:
    Short answer: yes, presigned URLs will work.
    The user doesn't need AWS credentials to access it
    Their browser downloads straight from S3 over HTTPS. Nothing in our bucket setup blocks that: there's no bucket policy, and the bucket stays private.
    I've already given the app's ECS task role S3 read access, so you don't need to change anything there.

    Two things to keep in mind:
    Create the URL when the user clicks, not when the page loads, and keep the expiry short (e.g. 5 minutes). Each click gets a fresh link, so an old or shared link soon stops working. A download that has already started still finishes. Creating a URL is free and doesn't call AWS.
    Use a normal link or redirect, not a JavaScript fetch. The bucket has no CORS rule, so fetch would fail.

    How this function is used against that advice:
    The links are created when the page loads, not when clicked, so a 5-minute link would expire on a page left open longer.
    Instead the caller re-signs the links every few minutes with st.fragment to keep them valid without requiring the user to reload the page.
    How it works: every 4 minutes Streamlit reruns only the fragment, so with the 10-minute expiry the links always have at least 6 minutes left, however long the page stays open.
    The links are normal links (st.column_config.LinkColumn opens them in a new tab), not a JavaScript fetch, so the missing CORS rule doesn't matter.

    Why not longer expiry or create the link on button click?
    A long expiry (e.g. 3 hours): it's the simplest, but shared links stay usable for hours,
        which goes against the advice. It also isn't reliable:
        a presigned URL stops working when the credentials that signed it expire.
        The ECS task role's temporary credentials rotate, so a link set to last 3 hours could fail sooner.
    A button that creates the link when clicked:
        the browser won't open a new tab from a Streamlit button without JavaScript.
        Reviewers would click once to create the link and again to open it,
        and you'd need extra state to show the link.
    """
    filename = PurePosixPath(key).name
    return s3_client.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": bucket,
            "Key": key,
            # inline plus a real content type lets the browser show PDFs in the new tab
            "ResponseContentDisposition": f"inline; filename*=UTF-8''{quote(filename, safe='')}",
            "ResponseContentType": mimetypes.guess_type(filename)[0] or "application/octet-stream",
        },
        ExpiresIn=expires_in,
    )
