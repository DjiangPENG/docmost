from importer.docmost_importer import (
    DocmostImporter,
    count_remote_blocks,
    count_source_blocks,
)


class FakeClient:
    def __init__(self):
        self.login_calls = 0
        self.uploads = []
        self.pages = {}
        self.tree = {
            "type": "doc",
            "content": [
                {"type": "heading"},
                {"type": "image", "attrs": {"src": "/api/files/att1.png"}},
                {"type": "codeBlock"},
                {"type": "table"},
                {"type": "callout"},
            ],
        }
        self.visible_after = 2
        self.reads = 0

    def login(self, email, password):
        self.login_calls += 1
        self.session = f"sess-{self.login_calls}"

    def has_valid_session(self):
        return True

    def read_local_file(self, path):
        return b"PNG" + path.encode()

    def upload_attachment(self, filename, content, mime):
        self.uploads.append((filename, content, mime))
        return {"id": f"att{len(self.uploads)}"}

    def get_page(self, page_id):
        self.reads += 1
        content = "最终正文 标记" if self.reads >= self.visible_after else "旧内容"
        return {"id": page_id, "content": content}

    def get_page_tree(self, page_id):
        return self.tree


class FakeCollab:
    def __init__(self):
        self.writes = 0

    def create_page_markdown(self, **kwargs):
        self.writes += 1
        assert kwargs["token"] == "internal-secret"
        assert kwargs["user"]["role"] == "admin"
        return {"page_id": "page-1", "state": "applied"}


def make_importer(client, collab, clock):
    def sleep(seconds):
        clock[0] += seconds

    return DocmostImporter(
        client,
        collab,
        internal_token="internal-secret",
        sleep=sleep,
        now=lambda: clock[0],
        poll_interval=0.5,
        max_wait=16.0,
    )


def test_login_session_reused_across_imports():
    client = FakeClient()
    collab = FakeCollab()
    clock = [0.0]
    importer = make_importer(client, collab, clock)
    for i in range(3):
        result = importer.import_markdown(
            email="admin@example.com",
            password="pw",
            space_id="s1",
            title=f"文档 {i}",
            markdown="正文",
            marker="标记",
        )
        assert result.state == "confirmed"
    assert client.login_calls == 1
    assert importer.login_count == 1


def test_image_upload_sets_attachment_id_and_api_prefix():
    client = FakeClient()
    collab = FakeCollab()
    clock = [0.0]
    importer = make_importer(client, collab, clock)
    result = importer.import_markdown(
        email="admin@example.com",
        password="pw",
        space_id="s1",
        title="带图",
        markdown="![示意](images/arch.png)\n\n![已有](/api/files/existing.png)",
        marker="标记",
    )
    assert result.state == "confirmed"
    assert client.uploads == [("arch.png", b"PNGimages/arch.png", "image/png")]
    assert result.uploaded_images["images/arch.png"]["url"] == "/api/files/att1/arch.png"
    assert client.uploads[0][1].startswith(b"PNG")  # uploaded content
    # anonymous share page URL must be API-prefixed (not frontend route)


def test_collab_write_and_poll_confirmation_timing():
    client = FakeClient()
    client.visible_after = 17
    collab = FakeCollab()
    clock = [0.0]
    importer = make_importer(client, collab, clock)
    result = importer.import_markdown(
        email="a@b.c", password="pw", space_id="s1", title="周报", markdown="内容", marker="标记"
    )
    assert result.state == "confirmed"
    assert collab.writes == 1
    assert 0.5 <= clock[0] <= 12.0
    assert client.reads >= 3


def test_poll_timeout_16s_marks_unconfirmed_no_retry():
    class NeverVisibleClient(FakeClient):
        def get_page(self, page_id):
            self.reads += 1
            return {"id": page_id, "content": "旧内容"}

    client = NeverVisibleClient()
    collab = FakeCollab()
    clock = [0.0]
    importer = make_importer(client, collab, clock)
    result = importer.import_markdown(
        email="a@b.c", password="pw", space_id="s1", title="x", markdown="y", marker="标记"
    )
    assert result.state == "result_unknown"
    assert collab.writes == 1  # no automatic retry
    assert clock[0] == 16.0


def test_block_reconciliation_counts_and_mismatch():
    markdown = (
        "# 标题\n\n![图](a.png)\n\n```python\nprint(1)\n```\n\n"
        "| a | b |\n| --- | --- |\n| 1 | 2 |\n\n:::info 提示\n内容\n:::\n"
    )
    counts = count_source_blocks(markdown)
    assert counts == {"image": 1, "codeBlock": 1, "table": 1, "callout": 1, "heading": 1}
    remote = count_remote_blocks(
        {
            "type": "doc",
            "content": [
                {"type": "heading"},
                {"type": "image"},
                {"type": "codeBlock"},
                {"type": "table"},
                {"type": "callout"},
            ],
        }
    )
    assert remote == counts
    client = FakeClient()
    collab = FakeCollab()
    clock = [0.0]
    result = make_importer(client, collab, clock).import_markdown(
        email="a@b.c", password="pw", space_id="s1", title="t", markdown=markdown, marker="标记"
    )
    assert result.reconciliation["consistent"] is True
