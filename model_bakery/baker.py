import collections
from os.path import dirname, join
from typing import (
    Any,
    Callable,
    Dict,
    Generic,
    Iterator,
    List,
    Optional,
    Set,
    Type,
    Union,
    cast,
    overload,
)

from django.apps import apps
from django.conf import settings
from django.db.models import (
    AutoField,
    BooleanField,
    Field,
    FileField,
    ForeignKey,
    ManyToManyField,
    Model,
    OneToOneField,
)
from django.db.models.fields import NOT_PROVIDED
from django.db.models.fields.proxy import OrderWrt
from django.db.models.fields.related import (
    ReverseManyToOneDescriptor as ForeignRelatedObjectsDescriptor,
)
from django.db.models.fields.reverse_related import ManyToOneRel, OneToOneRel

from . import generators, random_gen
from ._types import M, NewM
from .content_types import BAKER_CONTENTTYPES
from .exceptions import (
    AmbiguousModelName,
    CustomBakerNotFound,
    InvalidCustomBaker,
    InvalidQuantityException,
    ModelNotFound,
    RecipeIteratorEmpty,
)
from .utils import (
    import_from_str,
    seq,  # noqa: F401 - Enable seq to be imported from recipes
)

if BAKER_CONTENTTYPES:
    from django.contrib.contenttypes import models as contenttypes_models
    from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
else:
    contenttypes_models = None
    GenericRelation = None

recipes = None

# FIXME: use pkg_resource
mock_file_jpeg = join(dirname(__file__), "mock_img.jpeg")
mock_file_txt = join(dirname(__file__), "mock_file.txt")

MAX_MANY_QUANTITY = 5


def _valid_quantity(quantity: Optional[Union[str, int]]) -> bool:
    return quantity is not None and (not isinstance(quantity, int) or quantity < 1)


def _is_auto_datetime_field(field: Field) -> bool:
    return getattr(field, "auto_now_add", False) or getattr(field, "auto_now", False)


def seed(seed: Union[int, float, str, bytes, bytearray, None]) -> None:
    Baker.seed(seed)


@overload
def make(
    _model: Union[str, Type[M]],
    _quantity: None = None,
    make_m2m: bool = False,
    _save_kwargs: Optional[Dict] = None,
    _refresh_after_create: bool = False,
    _create_files: bool = False,
    _using: str = "",
    _bulk_create: bool = False,
    **attrs: Any,
) -> M: ...


@overload
def make(
    _model: Union[str, Type[M]],
    _quantity: int,
    make_m2m: bool = False,
    _save_kwargs: Optional[Dict] = None,
    _refresh_after_create: bool = False,
    _create_files: bool = False,
    _using: str = "",
    _bulk_create: bool = False,
    _fill_optional: Union[List[str], bool] = False,
    **attrs: Any,
) -> List[M]: ...


def make(
    _model,
    _quantity: Optional[int] = None,
    make_m2m: bool = False,
    _save_kwargs: Optional[Dict] = None,
    _refresh_after_create: bool = False,
    _create_files: bool = False,
    _using: str = "",
    _bulk_create: bool = False,
    _fill_optional: Union[List[str], bool] = False,
    **attrs: Any,
):
    """Create a persisted instance from a given model its associated models.

    Baker fills the fields with random values, or you can specify which
    fields you want to define its values by yourself.
    """
    _save_kwargs = _save_kwargs or {}
    attrs.update({"_fill_optional": _fill_optional})
    baker: Baker = Baker.create(
        _model, make_m2m=make_m2m, create_files=_create_files, _using=_using
    )
    if _valid_quantity(_quantity):
        raise InvalidQuantityException

    if _quantity and _bulk_create:
        return bulk_create(baker, _quantity, _save_kwargs=_save_kwargs, **attrs)
    elif _quantity:
        return [
            baker.make(
                _save_kwargs=_save_kwargs,
                _refresh_after_create=_refresh_after_create,
                **attrs,
            )
            for _ in range(_quantity)
        ]

    return baker.make(
        _save_kwargs=_save_kwargs, _refresh_after_create=_refresh_after_create, **attrs
    )


@overload
def prepare(
    _model: Union[str, Type[M]],
    _quantity: None = None,
    _save_related: bool = False,
    _using: str = "",
    **attrs,
) -> M: ...


@overload
def prepare(
    _model: Union[str, Type[M]],
    _quantity: int,
    _save_related: bool = False,
    _using: str = "",
    _fill_optional: Union[List[str], bool] = False,
    **attrs,
) -> List[M]: ...


def prepare(
    _model: Union[str, Type[M]],
    _quantity: Optional[int] = None,
    _save_related: bool = False,
    _using: str = "",
    _fill_optional: Union[List[str], bool] = False,
    **attrs,
):
    """Create but do not persist an instance from a given model.

    Baker fills the fields with random values, or you can specify which
    fields you want to define its values by yourself.
    """
    attrs.update({"_fill_optional": _fill_optional})
    baker = Baker.create(_model, _using=_using)
    if _valid_quantity(_quantity):
        raise InvalidQuantityException

    if _quantity:
        return [
            baker.prepare(_save_related=_save_related, **attrs)
            for i in range(_quantity)
        ]

    return baker.prepare(_save_related=_save_related, **attrs)


def _recipe(name: str) -> Any:
    app_name, recipe_name = name.rsplit(".", 1)
    try:
        module = apps.get_app_config(app_name).module
        pkg = module.__package__ if module else app_name
    except LookupError:
        pkg = app_name
    return import_from_str(".".join((pkg, "baker_recipes", recipe_name)))


def make_recipe(baker_recipe_name, _quantity=None, _using="", **new_attrs):
    return _recipe(baker_recipe_name).make(
        _quantity=_quantity, _using=_using, **new_attrs
    )


def prepare_recipe(
    baker_recipe_name, _quantity=None, _save_related=False, _using="", **new_attrs
):
    return _recipe(baker_recipe_name).prepare(
        _quantity=_quantity, _save_related=_save_related, _using=_using, **new_attrs
    )


class ModelFinder:
    """Encapsulates all the logic for finding a model to Baker."""

    _unique_models: Optional[Dict[str, Type[Model]]] = None
    _ambiguous_models: Optional[List[str]] = None

    def get_model(self, name: str) -> Type[Model]:
        """Get a model.

        Args:
        name (str): A name on the form 'applabel.modelname' or 'modelname'

        Returns:
            object: a model class

        """
        try:
            if "." in name:
                app_label, model_name = name.split(".")
                model = apps.get_model(app_label, model_name)
            else:
                model = self.get_model_by_name(name)
        except LookupError:
            model = None

        if not model:
            raise ModelNotFound(f"Could not find model '{name.title()}'.")

        return model

    def get_model_by_name(self, name: str) -> Optional[Type[Model]]:
        """Get a model by name.

        If a model with that name exists in more than one app, raises
        AmbiguousModelName.
        """
        name = name.lower()

        if self._unique_models is None or self._ambiguous_models is None:
            self._populate()

        if name in cast(List, self._ambiguous_models):
            raise AmbiguousModelName(
                f"{name.title()} is a model in more than one app. "
                'Use the form "app.model".'
            )

        return cast(Dict, self._unique_models).get(name)

    def _populate(self) -> None:
        """Cache models for faster self._get_model."""
        unique_models = {}
        ambiguous_models = []

        all_models = apps.all_models

        for app_model in all_models.values():
            for name, model in app_model.items():
                if name not in unique_models:
                    unique_models[name] = model
                else:
                    ambiguous_models.append(name)

        for name in ambiguous_models:
            unique_models.pop(name, None)

        self._ambiguous_models = ambiguous_models
        self._unique_models = unique_models


def is_iterator(value: Any) -> bool:
    return isinstance(value, collections.abc.Iterator)


def _custom_baker_class() -> Optional[Type]:
    """Return the specified custom baker class.

    Returns:
        object: The custom class is specified by BAKER_CUSTOM_CLASS in Django's
        settings, or None if no custom class is defined.

    """
    custom_class_string = getattr(settings, "BAKER_CUSTOM_CLASS", None)
    if custom_class_string is None:
        return None

    try:
        baker_class = import_from_str(custom_class_string)

        for required_function_name in ("make", "prepare"):
            if not hasattr(baker_class, required_function_name):
                raise InvalidCustomBaker(
                    f'Custom Baker classes must have a "{required_function_name}" function'
                )

        return baker_class
    except ImportError:
        raise CustomBakerNotFound(
            f"Could not find custom baker class '{custom_class_string}'"
        )


class Baker(Generic[M]):
    SENTINEL = object()
    attr_mapping: Dict[str, Any] = {}
    type_mapping: Dict = {}
    _global_seed: Union[object, int, float, str, bytes, bytearray, None] = SENTINEL
    finder = ModelFinder()

    @classmethod
    def seed(cls, seed: Union[int, float, str, bytes, bytearray, None]) -> None:
        """Set the global seed for random value generation."""
        cls._global_seed = seed
        random_gen.seed(seed)

    @classmethod
    def create(
        cls, _model: Union[str, Type[NewM]], make_m2m: bool = False, 
        create_files: bool = False, _using: str = ''
    ) -> 'Baker[NewM]':
        """Create the baker class defined by the `BAKER_CUSTOM_CLASS` setting."""
        custom_baker_class = _custom_baker_class()
        if custom_baker_class:
            return custom_baker_class(_model, make_m2m, create_files, _using)
        return cls(_model, make_m2m, create_files, _using)

    def __init__(
        self, _model: Union[str, Type[M]], make_m2m: bool = False,
        create_files: bool = False, _using: str = ''
    ) -> None:
        """Initialize the Baker instance with the model and settings."""
        if isinstance(_model, str):
            self.model = self.finder.get_model(_model)
        else:
            self.model = _model
            
        self.make_m2m = make_m2m
        self.create_files = create_files
        self._using = _using
        self.init_type_mapping()

    def init_type_mapping(self) -> None:
        """Initialize the default type mapping for field generators."""
        self.type_mapping = {
            AutoField: generators.positive_integer,
            BooleanField: generators.boolean,
            FileField: generators.random_file,
            ForeignKey: generators.foreign_key,
            ManyToManyField: generators.m2m,
            OneToOneField: generators.foreign_key,
            OrderWrt: generators.positive_integer,
        }
        
        if BAKER_CONTENTTYPES:
            self.type_mapping[GenericForeignKey] = generators.generic_foreign_key

    def make(
        self, _save_kwargs: Optional[Dict[str, Any]] = None,
        _refresh_after_create: bool = False, _from_manager=None,
        _fill_optional: Union[List[str], bool] = False, **attrs: Any
    ) -> M:
        """Create and persist an instance of the model associated with Baker instance."""
        return self._make(
            commit=True,
            commit_related=True,
            _save_kwargs=_save_kwargs,
            _refresh_after_create=_refresh_after_create,
            _from_manager=_from_manager,
            _fill_optional=_fill_optional,
            **attrs
        )

    def prepare(
        self, _save_related=False, _fill_optional: Union[List[str], bool] = False, **attrs: Any
    ) -> M:
        """Create, but do not persist, an instance of the associated model."""
        return self._make(
            commit=False,
            commit_related=_save_related,
            _fill_optional=_fill_optional,
            **attrs
        )

    def get_fields(self) -> Set[Any]:
        """Get all fields from the model including related fields."""
        return set(
            field for field in self.model._meta.get_fields()
            if not field.auto_created or field.concrete
        )

    def _make(
        self, commit=True, commit_related=True, _save_kwargs=None,
        _refresh_after_create=False, _from_manager=None, **attrs: Any
    ) -> M:
        """Internal method to create model instances."""
        self._clean_attrs(attrs)
        _save_kwargs = _save_kwargs or {}
        
        instance = self.instance(attrs, commit, _save_kwargs, _from_manager)
        
        if commit:
            if commit_related:
                self._handle_one_to_many(instance, attrs)
                self._handle_m2m(instance)
            if _refresh_after_create:
                instance.refresh_from_db()
        
        return instance

    def m2m_value(self, field: ManyToManyField) -> List[Any]:
        """Generate values for many-to-many fields."""
        if not self.make_m2m:
            return []
        return generators.m2m(field, self._using)

    def instance(
        self, attrs: Dict[str, Any], _commit, _save_kwargs, _from_manager
    ) -> M:
        """Create a model instance with the given attributes."""
        if _from_manager:
            manager = _from_manager
        elif self._using:
            manager = self.model._base_manager.using(self._using)
        else:
            manager = self.model._base_manager
            
        instance = manager.model()
        
        for field in self.get_fields():
            if field.name in attrs:
                value = attrs[field.name]
            elif not self._skip_field(field):
                value = self.generate_value(field, _commit)
            else:
                continue
                
            setattr(instance, field.name, value)
        
        if _commit:
            instance.save(**_save_kwargs)
            self._handle_auto_now(instance, attrs)
            
        return instance

    def create_by_related_name(
        self, instance: Model, related: Union[ManyToOneRel, OneToOneRel]
    ) -> None:
        """Create related objects through the reverse relation."""
        if isinstance(related, OneToOneRel):
            make(self.model, **{related.field.name: instance})
        else:
            make(self.model, **{related.field.name: instance})

    def _clean_attrs(self, attrs: Dict[str, Any]) -> None:
        """Clean attributes by removing any that start with _."""
        for key in list(attrs.keys()):
            if key.startswith('_'):
                attrs.pop(key)

    def _skip_field(self, field: Field) -> bool:
        """Determine if a field should be skipped during instance creation."""
        return (
            getattr(field, 'primary_key', False) or
            _is_auto_datetime_field(field) or
            isinstance(field, GenericForeignKey)
        )

    def _handle_auto_now(self, instance: Model, attrs: Dict[str, Any]) -> None:
        """Handle fields with auto_now or auto_now_add."""
        for field in self.get_fields():
            if _is_auto_datetime_field(field) and field.name not in attrs:
                setattr(instance, field.name, generators.now())
                instance.save()

    def _handle_one_to_many(self, instance: Model, attrs: Dict[str, Any]) -> None:
        """Handle one-to-many relationships."""
        for field in self.get_fields():
            if isinstance(field, ForeignRelatedObjectsDescriptor):
                related = self._remote_field(field)
                if related.name in attrs:
                    self.create_by_related_name(instance, related)

    def _handle_m2m(self, instance: Model) -> None:
        """Handle many-to-many relationships."""
        if not self.make_m2m:
            return
            
        for field in self.model._meta.many_to_many:
            if not field.remote_field.through._meta.auto_created:
                continue
            value = self.m2m_value(field)
            if value:
                getattr(instance, field.name).set(value)

    def _handle_generic_foreign_keys(
        self, instance: Model, attrs: Dict[str, Any]
    ) -> None:
        """Set content type and object id for GenericForeignKey fields."""
        if not BAKER_CONTENTTYPES:
            return
            
        for field in self.get_fields():
            if isinstance(field, GenericForeignKey):
                if field.name not in attrs:
                    generators.generic_foreign_key(field)

    def _remote_field(
        self, field: Union[ForeignKey, OneToOneField]
    ) -> Union[OneToOneRel, ManyToOneRel]:
        """Get the remote field for a foreign key or one-to-one field."""
        return field.remote_field

    def generate_value(self, field: Field, commit: bool = True) -> Any:
        """Generate a value for the given field based on precedence rules."""
        if hasattr(field, 'default') and field.default != NOT_PROVIDED:
            return field.default
            
        if hasattr(field, 'db_default') and field.db_default != NOT_PROVIDED:
            return field.db_default
            
        if field.name in self.attr_mapping:
            return self.attr_mapping[field.name]
            
        if hasattr(field, 'choices') and field.choices:
            return generators.random_choice(field)
            
        if field.__class__ in self.type_mapping:
            generator = self.type_mapping[field.__class__]
            required = get_required_values(generator, field)
            return generator(field, **required)
            
        return generators.random_gen.get_value(field)


def get_required_values(
    generator: Callable, field: Field
) -> Dict[str, Union[bool, int, str, List[Callable]]]:
    """Get required values for a generator from the field.

    If required value is a function, calls it with field as argument. If
    required value is a string, simply fetch the value from the field
    and return.
    """
    required_values = {}  # type: Dict[str, Any]
    if hasattr(generator, "required"):
        for item in generator.required:  # type: ignore[attr-defined]
            if callable(item):  # baker can deal with the nasty hacking too!
                key, value = item(field)
                required_values[key] = value

            elif isinstance(item, str):
                required_values[item] = getattr(field, item)

            else:
                raise ValueError(
                    f"Required value '{item}' is of wrong type. Don't make baker sad."
                )

    return required_values


def filter_rel_attrs(field_name: str, **rel_attrs) -> Dict[str, Any]:
    clean_dict = {}

    for k, v in rel_attrs.items():
        if k.startswith(f"{field_name}__"):
            splitted_key = k.split("__")
            key = "__".join(splitted_key[1:])
            clean_dict[key] = v
        else:
            clean_dict[k] = v

    return clean_dict


def _save_related_objs(model, objects, _using=None) -> None:
    """Recursively save all related foreign keys for each entry."""
    _save_kwargs = {"using": _using} if _using else {}

    fk_fields = [
        f for f in model._meta.fields if isinstance(f, (OneToOneField, ForeignKey))
    ]

    for fk in fk_fields:
        fk_objects = []
        for obj in objects:
            fk_obj = getattr(obj, fk.name, None)
            if fk_obj and not fk_obj.pk:
                fk_objects.append(fk_obj)

        if fk_objects:
            _save_related_objs(fk.related_model, fk_objects)
            for i, fk_obj in enumerate(fk_objects):
                fk_obj.save(**_save_kwargs)
                setattr(objects[i], fk.name, fk_obj)


def bulk_create(baker: Baker[M], quantity: int, **kwargs) -> List[M]:
    """
    Bulk create entries and all related FKs as well.

    Important: there's no way to avoid save calls since Django does
    not return the created objects after a bulk_insert call.
    """
    # Create a list of entries by calling the prepare method of the Baker instance
    # quantity number of times, passing in the additional keyword arguments
    entries = [
        baker.prepare(
            **kwargs,
        )
        for _ in range(quantity)
    ]

    _save_related_objs(baker.model, entries, _using=baker._using)

    # Use the desired database to create the entries
    if baker._using:
        manager = baker.model._base_manager.using(baker._using)
    else:
        manager = baker.model._base_manager

    created_entries = manager.bulk_create(entries)

    # set many-to-many relations from kwargs
    for entry in created_entries:
        for field in baker.model._meta.many_to_many:
            if field.name in kwargs:
                through_model = getattr(entry, field.name).through
                through_model.objects.bulk_create(
                    [
                        through_model(
                            **{
                                field.remote_field.name: entry,
                                field.related_model._meta.model_name: obj,
                            }
                        )
                        for obj in kwargs[field.name]
                    ]
                )

        # set many-to-many relations that are specified using related name from kwargs
        for field in baker.model._meta.get_fields():
            if field.many_to_many and hasattr(field, "related_model"):
                reverse_relation_name = (
                    field.related_query_name
                    or field.related_name
                    or f"{field.related_model._meta.model_name}_set"
                )
                if reverse_relation_name in kwargs:
                    getattr(entry, reverse_relation_name).set(
                        kwargs[reverse_relation_name]
                    )

    return created_entries
