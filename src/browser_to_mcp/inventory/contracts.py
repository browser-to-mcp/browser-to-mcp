"""Separate user-granted destinations and limits from client-proposed selectors."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

Selector = Annotated[str, Field(min_length=1, max_length=512)]
Category = Annotated[str, Field(min_length=1, max_length=96)]
Token = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")]
Tokens = Annotated[
    dict[Token, Annotated[StrictInt, Field(ge=0, le=999)]], Field(min_length=1, max_length=32)
]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class InventoryScope(Closed):
    categories: list[Category] = Field(min_length=1, max_length=10)
    category_path_prefix: str
    product_path_prefix: str
    max_actions: StrictInt = Field(default=250, ge=4, le=400)

    @field_validator("category_path_prefix", "product_path_prefix")
    @classmethod
    def fixed_directory(cls, value):
        if not re.fullmatch(r"/(?:[a-zA-Z0-9_-]+/)+", value) or len(value) > 256:
            raise ValueError("Choose a specific absolute directory ending with a slash.")
        return value

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.categories)) != len(self.categories):
            raise ValueError("Choose each category once.")
        if self.product_path_prefix.startswith(self.category_path_prefix):
            raise ValueError("Keep product targets outside the category directory.")
        return self


class Listing(Closed):
    area: Selector
    rows: Selector
    link: Selector
    rating: Selector
    rating_tokens: Tokens
    next_selector: Selector
    end_selector: Selector
    empty_selector: Selector | None = None
    page_parameter: str | None = Field(default=None, pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
    page_filename: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_navigation(self):
        if (self.page_parameter is None) == (self.page_filename is None):
            raise ValueError("Choose a page parameter or a numbered file in the same directory.")
        if self.page_filename and not re.fullmatch(
            r"[A-Za-z0-9_.-]*\{page\}[A-Za-z0-9_.-]*", self.page_filename
        ):
            raise ValueError("Use a filename with exactly one {page} marker.")
        if sorted(self.rating_tokens.values()) != [1, 2, 3, 4, 5]:
            raise ValueError("Map one class token to each rating from 1 through 5.")
        return self


class Detail(Closed):
    title: Selector
    category: Selector
    upc: Selector
    price_incl_tax: Selector
    price_excl_tax: Selector
    stock: Selector
    description: Selector


class InventorySelectors(Closed):
    category_links: Selector
    listing: Listing
    detail: Detail

    @model_validator(mode="after")
    def fixed(self):
        selectors = [self.category_links, *self.detail.model_dump().values()]
        selectors.extend(
            v
            for k, v in self.listing.model_dump().items()
            if isinstance(v, str) and k != "page_filename"
        )
        if any("{" in s or "}" in s for s in selectors):
            raise ValueError("Selectors must be fixed CSS.")
        return self


class ForEach(Closed):
    """Two statically scoped stages. A child cannot add actions or re-enter its parent."""

    source: Literal["categories"]
    scope: InventoryScope
    listing: Listing
    detail: Detail
    max_pages: StrictInt = Field(ge=1, le=20)
    max_items: StrictInt = Field(ge=1, le=100)
    currency: Literal["GBP"] = "GBP"
    unique_by: Literal["upc"] = "upc"
    order_by: Literal["price_incl_tax,-rating,upc"] = "price_incl_tax,-rating,upc"
