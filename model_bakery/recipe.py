import collections
import copy
import itertools
from typing import (
    Any,
    Dict,
    Generic,
    List,
    Optional,
    Type,
    TypeVar,
    Union,
    cast,
    overload,
)

from django.db.models import Model

from . import baker
from ._types import M
from .exceptions import RecipeNotFound
from .utils import (
    get_calling_module,
    seq,  # noqa: F401 - Enable seq to be imported from recipes
)

finder = baker.ModelFinder()


class Recipe(Generic[M]):
    _T = TypeVar('_T', bound='Recipe[M]')

    def __init__(self, _model: Union[str, Type[M]], **attrs: Any) -> None:
        """Create a new recipe for model instances with default attributes."""
        self.model = _model
        self.attr_mapping = attrs

    def _mapping(self, _using: str, new_attrs: Dict[str, Any]) -> Dict[str, Any]:
        """Combine default and new attributes for model creation."""
        mapping = copy.deepcopy(self.attr_mapping)
        mapping.update(new_attrs)
        return mapping

    @overload
    def make(self, _quantity: None = None, make_m2m: bool = False,
             _refresh_after_create: bool = False, _create_files: bool = False,
             _using: str = '', _bulk_create: bool = False,
             _save_kwargs: Optional[Dict[str, Any]] = None, **attrs: Any) -> M:
        ...

    @overload
    def make(self, _quantity: int, make_m2m: bool = False,
             _refresh_after_create: bool = False, _create_files: bool = False,
             _using: str = '', _bulk_create: bool = False,
             _save_kwargs: Optional[Dict[str, Any]] = None, **attrs: Any) -> List[M]:
        ...

    def make(self, _quantity: Optional[int] = None, make_m2m: Optional[bool] = None,
             _refresh_after_create: Optional[bool] = None, _create_files: Optional[bool] = None,
             _using: str = '', _bulk_create: Optional[bool] = None,
             _save_kwargs: Optional[Dict[str, Any]] = None, **attrs: Any) -> Union[M, List[M]]:
        """Create and save model instance(s) with given attributes."""
        if _quantity is None:
            return baker.make(
                self.model,
                _model=self.model,
                make_m2m=make_m2m or False,
                _refresh_after_create=_refresh_after_create or False,
                _create_files=_create_files or False,
                _using=_using,
                _bulk_create=_bulk_create or False,
                _save_kwargs=_save_kwargs,
                **self._mapping(_using, attrs)
            )
        return [
            baker.make(
                self.model,
                _model=self.model,
                make_m2m=make_m2m or False,
                _refresh_after_create=_refresh_after_create or False,
                _create_files=_create_files or False,
                _using=_using,
                _bulk_create=_bulk_create or False,
                _save_kwargs=_save_kwargs,
                **self._mapping(_using, attrs)
            )
            for _ in range(_quantity)
        ]

    @overload
    def prepare(self, _quantity: None = None, _save_related: bool = False,
                _using: str = '', **attrs: Any) -> M:
        ...

    @overload
    def prepare(self, _quantity: int, _save_related: bool = False,
                _using: str = '', **attrs: Any) -> List[M]:
        ...

    def prepare(self, _quantity: Optional[int] = None, _save_related: bool = False,
                _using: str = '', **attrs: Any) -> Union[M, List[M]]:
        """Prepare model instance(s) without saving to database."""
        if _quantity is None:
            return baker.prepare(
                self.model,
                _save_related=_save_related,
                _using=_using,
                **self._mapping(_using, attrs)
            )
        return [
            baker.prepare(
                self.model,
                _save_related=_save_related,
                _using=_using,
                **self._mapping(_using, attrs)
            )
            for _ in range(_quantity)
        ]

    def extend(self: _T, **attrs: Any) -> _T:
        """Create new recipe with additional attributes."""
        new_recipe = copy.deepcopy(self)
        new_recipe.attr_mapping.update(attrs)
        return new_recipe


def _load_recipe_from_calling_module(recipe: str) -> Recipe[Model]:
    """Load `Recipe` from the string attribute given from the calling module.

    Args:
        recipe (str): the name of the recipe attribute within the module from
            which it should be loaded

    Returns:
        (Recipe): recipe resolved from calling module
    """
    recipe = getattr(get_calling_module(2), recipe)
    if recipe:
        return cast(Recipe[Model], recipe)
    else:
        raise RecipeNotFound


class RecipeForeignKey(Generic[M]):
    """A `Recipe` to use for making ManyToOne and OneToOne related objects."""

    def __init__(self, recipe: Recipe[M], one_to_one: bool) -> None:
        if isinstance(recipe, Recipe):
            self.recipe = recipe
            self.one_to_one = one_to_one
        else:
            raise TypeError("Not a recipe")


def foreign_key(
    recipe: Union[Recipe[M], str], one_to_one: bool = False
) -> RecipeForeignKey[M]:
    """Return a `RecipeForeignKey`.

    Return the callable, so that the associated `_model` will not be created
    during the recipe definition.

    This resolves recipes supplied as strings from other module paths or from
    the calling code's module.
    """
    if isinstance(recipe, str):
        # Load `Recipe` from string before handing off to `RecipeForeignKey`
        try:
            # Try to load from another module
            recipe = baker._recipe(recipe)
        except (AttributeError, ImportError, ValueError):
            # Probably not in another module, so load it from calling module
            recipe = _load_recipe_from_calling_module(cast(str, recipe))

    return RecipeForeignKey(cast(Recipe[M], recipe), one_to_one)


class related(Generic[M]):  # FIXME
    def __init__(self, *args: Union[str, Recipe[M]]) -> None:
        self.related = []  # type: List[Recipe[M]]
        for recipe in args:
            if isinstance(recipe, Recipe):
                self.related.append(recipe)
            elif isinstance(recipe, str):
                recipe = _load_recipe_from_calling_module(recipe)
                if recipe:
                    self.related.append(recipe)
                else:
                    raise RecipeNotFound
            else:
                raise TypeError("Not a recipe")

    def make(self) -> List[Union[M, List[M]]]:
        """Persist objects to m2m relation."""
        return [m.make() for m in self.related]
